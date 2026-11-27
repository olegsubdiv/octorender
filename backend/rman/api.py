import asyncio
import hashlib
import json
import os
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import (FastAPI, HTTPException, Query, Request, Response,
                     WebSocket, WebSocketDisconnect)
from fastapi.responses import FileResponse, PlainTextResponse
import httpx
from pydantic import BaseModel

from . import (applog, blend_pack, blend_probe, blender_versions, config, diag,
               power, render_device, sysinfo, updater, release_updates)
from .applog import log
from .db import Database
from .models import JobStatus
from .net import blender_sync, delivery, identity, worker
from .net.claims import ClaimsRuntime
from .net.files import CHUNK_SIZE, FileCache
from .net.http_transport import HttpTransport, PeerError
from .net.service import NetworkService
from .net.security import (install_network_guard, compatible_peers, peer_compatible, FarmAuth, peer_for_ui)
from .queue_manager import VIDEO_FORMATS, QueueManager, VariantError, output_dir_for


class JobsIn(BaseModel):
    blend_paths: list[str]


class ActionIn(BaseModel):
    action: str


class PatchIn(BaseModel):
    sort_order: float | None = None
    scene: str | None = None
    frame_start: int | None = None
    frame_end: int | None = None
    blender_id: str | None = None
    output_override: str | None = None
    extra_args: str | None = None
    # спека 2026-09-21: «всё равно рендерить по сети» при путевых варнингах
    force_network: bool | None = None


class EnabledIn(BaseModel):
    enabled: bool


class VariantSelectionIn(BaseModel):
    scene: str
    view_layer: str
    camera: str


class VariantCollectionIn(BaseModel):
    name: str
    render: bool


class VariantsIn(BaseModel):
    selections: list[VariantSelectionIn]
    collections: list[VariantCollectionIn] | None = None


class NodeIdsIn(BaseModel):
    # спека 2026-09-21: выбранные машины для сбора логов / деплоя
    node_ids: list[str]


class RenderIn(BaseModel):
    on: bool


# Окно, в течение которого пир считается онлайн. Одно на весь модуль: UI берёт
# флаг online из node_ticker, а команда пиру гейтится тем же порогом — иначе
# кнопка в UI была бы активна, а бэкенд отвечал бы 503.
PEER_ONLINE_S = 6


# E: раздача архива версии Blender (net_blender) упаковывает её лениво, по
# первому запросу — без лока конкурентные первые запросы одной версии
# упаковывали бы её параллельно (гонка за zip_path/sha_path, лишняя работа).
# Один Lock на версию, сам словарь локов — под одним общим guard-локом.
_pack_locks: dict[str, threading.Lock] = {}
_pack_locks_guard = threading.Lock()


def _pack_lock_for(key: str) -> threading.Lock:
    with _pack_locks_guard:
        lock = _pack_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _pack_locks[key] = lock
        return lock


def create_app(qm: QueueManager, get_blenders, rescan_blenders) -> FastAPI:
    ws_clients: set[WebSocket] = set()
    event_queue: asyncio.Queue = asyncio.Queue()
    loop_holder: dict = {}

    def on_bus_event(event: dict) -> None:
        loop = loop_holder.get("loop")
        if loop:
            loop.call_soon_threadsafe(event_queue.put_nowait, event)

    async def broadcaster():
        while True:
            event = await event_queue.get()
            dead = []
            for ws in list(ws_clients):
                try:
                    await ws.send_json(event)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                ws_clients.discard(ws)

    async def node_ticker():
        # "peers" — не только на входящий анонс: пир, переставший анонсировать
        # (упал/отключился), должен уйти в offline в UI и без нового пакета —
        # опрашиваем БД каждые 2 с и шлём событие только при изменении отпечатка
        peers_fingerprint: dict[str, object] = {"value": None}
        while True:
            await asyncio.sleep(2)
            node = await asyncio.to_thread(sysinfo.node_info)
            on_bus_event({"type": "node", "node": node})
            now = time.time()
            peers = [{**(peer_for_ui(p) if getattr(app.state, "network_guard", False) else p),
                       "online": p["last_seen"] > now - PEER_ONLINE_S}
                     for p in qm.db.peers()]
            def _sig(p: dict) -> tuple:
                # только значимые поля: hw содержит cpu_percent и менялся бы
                # каждым анонсом, заставляя слать peers-событие каждые 2 с
                try:
                    st = json.loads(p.get("status_json") or "{}")
                except ValueError:
                    st = {}
                return (p["node_id"], p["online"], st.get("status"),
                        json.dumps(st.get("work"), sort_keys=True), st.get("compatible"),
                        st.get("compatibility_reason"), st.get("render_on"))

            fingerprint = tuple(_sig(p) for p in peers)
            if fingerprint != peers_fingerprint["value"]:
                peers_fingerprint["value"] = fingerprint
                on_bus_event({"type": "peers", "peers": peers})

    async def update_checker():
        while True:
            await asyncio.sleep(30)
            if updates.automatic_due():
                await asyncio.to_thread(updates.check)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop_holder["loop"] = asyncio.get_running_loop()
        qm.bus.subscribe(on_bus_event)
        # прогреваем кэш GPU в фоне, чтобы первый node_info() не блокировал цикл
        threading.Thread(target=sysinfo.gpu_name, daemon=True).start()
        run_loop_task = asyncio.create_task(qm.run_loop())
        tasks = [asyncio.create_task(broadcaster()),
                 asyncio.create_task(node_ticker()),
                 asyncio.create_task(update_checker()),
                 run_loop_task]
        yield
        qm.stop()
        # даём активному рендеру шанс корректно завершиться (пауза + запись в БД)
        try:
            await asyncio.wait_for(run_loop_task, timeout=10)
        except Exception:
            pass
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(lifespan=lifespan)

    def state() -> dict:
        now = time.time()
        return {
            "render_on": qm.render_on,
            "jobs": [qm.job_out(j["id"]) for j in qm.db.list_jobs()
                     if j.get("hidden_at") is None],
            "node": sysinfo.node_info(),
            "blenders": get_blenders(),
            "settings": config.load_settings(),
            "updates": updates.snapshot(),
            "peers": [{**(peer_for_ui(p) if getattr(app.state, "network_guard", False) else p),
                       "online": p["last_seen"] > now - PEER_ONLINE_S}
                      for p in qm.db.peers()],
        }

    @app.get("/api/state")
    def get_state():
        return state()

    @app.get("/api/net/status")
    def net_status():
        return {"name": sysinfo.node_info()["name"], "node_id": qm.node_id,
                "app_version": config.APP_VERSION, "protocol_version": identity.PROTOCOL,
                "render_on": qm.render_on, "jobs_count": len(qm.db.list_jobs())}

    @app.post("/api/net/event")
    def net_event(request: Request, body: dict):
        request.app.state.net.handle_remote_event(body)
        return {"ok": True}

    @app.get("/api/net/snapshot")
    def net_snapshot(request: Request):
        return request.app.state.net.local_snapshot()

    @app.post("/api/net/render")
    def net_render(body: RenderIn):
        # Адресная команда от соседнего узла: ведёт в тот же set_render_on, что и
        # локальный тумблер, поэтому поведение идентично (мгновенный стоп, задача
        # возвращается в QUEUED). Локальный режим означает «не участвую в сети» —
        # значит и команд извне не принимаем.
        if not config.load_settings().get("net_online", True):
            raise HTTPException(403, "Узел в локальном режиме")
        if getattr(app.state, "update_restarting", False):
            raise HTTPException(409, "Приложение перезапускается после обновления")
        qm.set_render_on(body.on)
        return {"on": qm.render_on}

    def _try_reingest(request: Request, sha256: str) -> bool:
        # #1: хэш вытеснили из кэша (LRU) или узел просто ещё не видел этот
        # конкретный файл переупакованным — если этот же узел является
        # владельцем задачи, чьи исходники на диске всё ещё дают этот sha256,
        # восстанавливаем запись прямо по ходу запроса вместо честного 404.
        # `reingest` — опционален (не выставлен в build_app или в
        # облегчённых тестовых приложениях) — тогда просто нет самолечения.
        reingest = getattr(request.app.state, "reingest", None)
        return reingest is not None and reingest(sha256)

    @app.get("/api/net/have/{sha256}")
    def net_have(sha256: str, request: Request):
        cache: FileCache = request.app.state.cache
        if not cache.has(sha256) and not _try_reingest(request, sha256):
            return {"have": False, "size": None}
        return {"have": True, "size": cache.path_of(sha256).stat().st_size}

    @app.get("/api/net/file/{sha256}")
    def net_file(sha256: str, request: Request, offset: int = Query(0, ge=0)):
        cache: FileCache = request.app.state.cache
        if not cache.has(sha256) and not _try_reingest(request, sha256):
            raise HTTPException(404, "Файла нет в кэше")
        path = cache.path_of(sha256)
        total = path.stat().st_size
        chunk_len = max(0, min(CHUNK_SIZE, total - offset))
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read(chunk_len)
        cache.db.cache_touch(sha256, time.time())
        return Response(content=data, media_type="application/octet-stream",
                        headers={"X-Total-Size": str(total),
                                 "X-Chunk-Size": str(len(data))})

    @app.post("/api/net/frame/{job_id}/{frame}")
    async def net_frame(job_id: str, frame: int, request: Request,
                        sha256: str = Query(...), node_id: str = Query(...),
                        generation: int = Query(0, ge=0),
                        render_started_at: float | None = Query(None),
                        render_finished_at: float | None = Query(None)):
        data = await request.body()
        try:
            # запись файла кадра на диск — блокирующий I/O; owner_receive_frame
            # DB-лок сериализует приём с owner-reset и второй доставкой.
            return await asyncio.to_thread(
                delivery.owner_receive_frame, qm, job_id, frame, sha256,
                node_id, data, generation=generation,
                render_started_at=render_started_at, render_finished_at=render_finished_at)
        except ValueError:
            if qm.db.get_job(job_id) is None:
                raise HTTPException(404, "Задача не найдена")
            raise HTTPException(409, "Узел не является владельцем задачи")

    _THUMB_MAX_BYTES = 2 * 1024 * 1024  # 2 МиБ — предел миниатюры

    @app.post("/api/net/thumb/{job_id}/{frame}")
    async def net_thumb(job_id: str, frame: int, request: Request):
        # Best-effort довоз миниатюры (Task 7): в отличие от /net/frame здесь
        # нет ни хэша, ни статуса задачи — только ограничение размера тела,
        # т.к. миниатюра должна оставаться небольшой и после проверки подписи. Content-Length
        # проверяем заранее, но и читаем поток с обрывом по факту — на случай
        # отсутствующего/подложного заголовка.
        cl = request.headers.get("content-length")
        if cl is not None and int(cl) > _THUMB_MAX_BYTES:
            raise HTTPException(413, "Миниатюра слишком большая")
        chunks = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > _THUMB_MAX_BYTES:
                raise HTTPException(413, "Миниатюра слишком большая")
            chunks.append(chunk)
        data = b"".join(chunks)

        def _write() -> None:
            d = Path(qm.data_dir) / "previews"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{job_id}_{frame}.jpg").write_bytes(data)

        await asyncio.to_thread(_write)
        return {"ok": True}

    @app.get("/api/net/blender/{version}")
    def net_blender(version: str, request: Request):
        key = blender_sync.version_key(version)
        match = next((b for b in get_blenders()
                     if blender_sync.version_key(b["version"]) == key), None)
        if match is None:
            raise HTTPException(404, "Нет такой версии Blender")
        blenders_dir: Path = request.app.state.blenders_dir
        blenders_dir.mkdir(parents=True, exist_ok=True)
        zip_path = blenders_dir / f"blender-{key}.zip"
        sha_path = zip_path.parent / (zip_path.name + ".sha256")
        cache: FileCache = request.app.state.cache
        # per-version лок: конкурентные первые запросы одной и той же версии
        # упаковывают её ровно один раз, а не параллельно
        with _pack_lock_for(key):
            if not zip_path.exists():
                install_dir = Path(match["path"]).parent
                blender_sync.pack_installed(install_dir, zip_path)
                # авторитетен хэш из кэша (то, что реально легло на диск под этим
                # именем), а не возврат pack_installed — иначе пара sidecar/кэш
                # может разъехаться
                sha256 = cache.ingest(zip_path)
                sha_path.write_text(sha256, encoding="utf-8")
            else:
                sha256 = sha_path.read_text(encoding="utf-8").strip() if sha_path.exists() else None
                # самолечение: sidecar отсутствует (окно между записью zip и
                # sidecar) или указывает на хэш, которого нет в кэше (устарел/
                # повреждён) — переингестим архив и перезапишем sidecar вместо
                # того чтобы отдавать 500/протухший хэш
                if not sha256 or not cache.has(sha256):
                    sha256 = cache.ingest(zip_path)
                    sha_path.write_text(sha256, encoding="utf-8")
            return {"sha256": sha256, "size": zip_path.stat().st_size}

    @app.post("/api/jobs", status_code=201)
    def add_jobs(body: JobsIn):
        if not body.blend_paths:
            raise HTTPException(400, "Список файлов пуст")
        out = []
        for p in body.blend_paths:
            path = Path(p)
            if path.suffix.lower() != ".blend":
                raise HTTPException(400, f"Не .blend файл: {p}")
            if not path.exists():
                raise HTTPException(404, f"Файл не найден: {p}")
            out.append(qm.add_job(str(path)))
        return [qm.job_out(j["id"]) for j in out]

    def _save_cache_png(img, cache: Path) -> None:
        """Атомарная запись кэша превью: смерть процесса посреди save() иначе
        оставит ОБРЕЗАННЫЙ png, а `cache.exists()` сочтёт его валидным — превью
        осталось бы битым навсегда. Пишем во временный файл и подменяем."""
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".tmp")
        img.save(tmp, "PNG")
        os.replace(tmp, cache)

    def _job_or_404(job_id: str) -> dict:
        job = qm.job_out(job_id)
        if not job:
            raise HTTPException(404, "Задача не найдена")
        return job

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = _job_or_404(job_id)
        job["frames"] = qm.db.frames(job_id)
        return job

    @app.post("/api/jobs/{job_id}/action")
    def job_action(job_id: str, body: ActionIn):
        job = _job_or_404(job_id)
        status = job["status"]
        if body.action == "cancel":
            if status not in (JobStatus.QUEUED.value, JobStatus.RENDERING.value):
                raise HTTPException(409, "Задачу нельзя отменить")
            qm.cancel_job(job_id)
        elif body.action == "retry":
            if status not in (JobStatus.ERROR.value, JobStatus.CANCELED.value):
                raise HTTPException(409, "Задачу нельзя повторить")
            qm.retry_job(job_id)
        else:
            raise HTTPException(400, "Неизвестное действие")
        return qm.job_out(job_id)

    @app.post("/api/jobs/{job_id}/enabled")
    def set_job_enabled(job_id: str, body: EnabledIn):
        _job_or_404(job_id)
        qm.set_job_enabled(job_id, body.enabled)
        return qm.job_out(job_id)

    @app.patch("/api/jobs/{job_id}")
    def patch_job(job_id: str, body: PatchIn):
        job = _job_or_404(job_id)
        fields = body.model_dump(exclude_unset=True)
        if not fields:
            return job
        # Гейт владельца — ПЕРВЫМ, раньше проверок сцены и статуса (находка
        # финального ревью 2026-07-23: не-владелец мог править чужую
        # реплицированную задачу). sort_order исключён: порядок очереди
        # локальный, и чужую задачу в СВОЕЙ очереди двигать разрешено.
        owner = job.get("owner_id")
        if (owner not in (None, qm.node_id)) and (set(fields) - {"sort_order"}):
            raise HTTPException(
                403, "Задачу может править только её владелец")
        # Смена сцены у клона рвёт идентичность варианта — находка финального
        # ревью 2026-07-24: view_layer/camera выбраны под КОНКРЕТНУЮ сцену
        # клона (конструктор вариантов, B5), а PATCH менял scene без оглядки
        # на них. variant_script промахивался мимо кадров новой сцены и
        # рендерил ВСЕ её слои, а output_resolved пересчитывался путём,
        # утверждающим прежние view_layer/camera — тихая порча вывода,
        # реплицируемая на воркеры. Гейт — сразу после владельца (403 раньше
        # 400), раньше проверки существования новой сцены.
        if ("scene" in fields and fields["scene"] != job.get("scene")
                and (job.get("view_layer") or job.get("camera"))):
            raise HTTPException(400,
                "Смена сцены недоступна задаче-варианту — создайте клон "
                "с нужной сценой в конструкторе")
        if "extra_args" in fields:
            from .cli_args import ExtraArgsError, parse_and_validate
            try:
                parse_and_validate(fields["extra_args"])
            except ExtraArgsError as e:
                raise HTTPException(400, str(e)) from e
        for k in ("scene", "frame_start", "frame_end"):
            if k in fields and fields[k] is None:
                raise HTTPException(400, "Поле не может быть пустым: " + k)
        if "scene" in fields and fields["scene"] != job.get("scene"):
            scenes = job.get("scenes") or []
            sc = next((s for s in scenes if s["name"] == fields["scene"]), None)
            # scenes пуст только у задач без анализа (легаси) — им не мешаем
            if scenes and sc is None:
                raise HTTPException(400,
                    "Сцена не найдена в файле: " + fields["scene"])
            if sc and sc.get("file_format") in VIDEO_FORMATS:
                # анализ отвергает видео-формат активной сцены — смена сцены
                # не должна протаскивать его чёрным ходом (B24 + Task 2 плана:
                # edit_job теперь освежает file_format по сцене)
                raise HTTPException(400,
                    "Видео-формат вывода не поддерживается — переключите "
                    "сцену на секвенцию кадров (PNG/EXR)")
        # force_network — переключатель, а не правка параметров рендера: его
        # можно дёргать и во время рендера/анализа (гейт воркера прочтёт флаг
        # при следующем выборе задачи), как и sort_order
        if set(fields) - {"sort_order", "force_network"} and job["status"] in (
                JobStatus.RENDERING.value, JobStatus.ANALYZING.value):
            raise HTTPException(
                409, "Задачу нельзя редактировать во время рендера или анализа")
        start = fields.get("frame_start", job["frame_start"])
        end = fields.get("frame_end", job["frame_end"])
        if start > end:
            raise HTTPException(400, "Начальный кадр больше конечного")
        qm.edit_job(job_id, fields)
        return qm.job_out(job_id)

    @app.post("/api/jobs/{job_id}/variants")
    def create_variants(job_id: str, body: VariantsIn):
        # Гейты и вся бизнес-логика — в qm.create_variants (B5, спека
        # "Создание клонов"): она уже знает форму scenes_json/варнингов/
        # токенов, роуту незачем её дублировать. VariantError несёт свой
        # HTTP-код — тот же приём, что и PeerError в peer_render ниже.
        try:
            return qm.create_variants(
                job_id, [s.model_dump() for s in body.selections],
                [c.model_dump() for c in body.collections]
                if body.collections is not None else None)
        except VariantError as e:
            raise HTTPException(e.status, e.detail) from e

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete_job(job_id: str):
        _job_or_404(job_id)
        qm.delete_job(job_id)

    @app.post("/api/jobs/{job_id}/hide", status_code=204)
    def hide_job(job_id: str):
        # «удаление» чужой DONE из UI — скрыть только на этом ПК (спека
        # 2026-07-26). Явная ручка, а не ветка DELETE: в гонке «жму скрыть,
        # а владелец сделал retry» она безопасно откажет, а не снесёт
        # задачу всей сети tombstone'ом.
        job = _job_or_404(job_id)
        if job.get("owner_id") in (None, qm.node_id):
            raise HTTPException(400, "Своя задача удаляется, а не скрывается")
        if job["status"] != JobStatus.DONE.value:
            raise HTTPException(409, "Задача уже не завершена — список обновился")
        qm.hide_job(job_id)

    @app.get("/api/jobs/{job_id}/paths")
    def job_paths(job_id: str):
        """Пути для быстрых действий B10 (открыть файл/папку вывода/последний
        кадр во внешнем просмотрщике). output_dir считается тем же хелпером
        output_dir_for, которым пользуется доставка кадров — отдельный расчёт
        на фронте завёл бы второй источник правды, способный разъехаться с
        реальным.
        I2 (пере-ревью): blend_path/output_dir отдаются null, если файла/папки
        реально нет на диске — иначе кнопка футера дизейблится по «paths ещё не
        загружен», а не по факту отсутствия цели, и клик по ней был тихим
        no-op (open_path сам гардит exists, но фронт об этом не знал)."""
        job = _job_or_404(job_id)
        scene = next((s for s in job["scenes"] if s["name"] == job["scene"]), None)
        out_dir = output_dir_for(
            job["blend_path"],
            # B6: раскрытый путь (output_resolved), а не сырой шаблон с
            # токенами — иначе кнопка «Открыть папку» указывала бы на
            # несуществующий путь с буквальным "{scene}"
            qm.effective_output(job) or (scene or {}).get("output_path"))
        blend_path = job["blend_path"] if Path(job["blend_path"]).is_file() else None
        # T7 DRY: job_out уже вычисляет last_output_file той же семантикой
        # (ORDER BY frame DESC, output_file IS NOT NULL) — пересчёт здесь по
        # всем кадрам задачи был вторым источником правды.
        last = job["last_output_file"]
        # Task 12: кнопка «весь лог» в футере — фронт не знает data_dir, поэтому
        # готовый путь отдаёт бэк; null, если лог ещё не создан (задача не
        # запускалась на этом узле), чтобы кнопка не открывала пустоту.
        log_path = Path(qm.data_dir) / "logs" / f"{job_id}.log"
        return {"blend_path": blend_path,
                "output_dir": str(out_dir) if out_dir and out_dir.is_dir() else None,
                "last_frame": last,
                "log_path": str(log_path) if log_path.exists() else None}

    @app.get("/api/jobs/{job_id}/preview")
    def job_preview(job_id: str):
        _job_or_404(job_id)
        frame = qm.db.last_done_frame(job_id)
        if not frame:
            raise HTTPException(404, "Нет готовых кадров")
        # Task 6: миниатюру с применённым view transform сам пишет Blender
        # (render_write, см. render_script._preview_block) — если она есть,
        # отдаём её и не трогаем PIL вообще (снимает 415 для EXR).
        blender_jpg = (Path(qm.data_dir) / "previews" /
                       f"{job_id}_{frame['frame']}.jpg")
        if blender_jpg.exists():
            return FileResponse(blender_jpg)
        src = Path(frame["output_file"])
        ext = src.suffix.lower()
        if ext == ".exr":
            raise HTTPException(415, "Превью недоступно для EXR")
        if not src.exists():
            raise HTTPException(404, "Файл кадра не найден")
        if ext in {".png", ".jpg", ".jpeg", ".webp"}:
            return FileResponse(src)
        if ext in {".tif", ".tiff", ".tga", ".bmp"}:
            cache = (Path(qm.data_dir) / "previews" /
                     f"{job_id}_{frame['frame']}_{int(frame['finished_at'] or 0)}.png")
            if not cache.exists():
                from PIL import Image
                img = Image.open(src)
                img.thumbnail((512, 512))
                _save_cache_png(img, cache)
            return FileResponse(cache)
        raise HTTPException(415, f"Превью недоступно для {ext}")

    @app.get("/api/jobs/{job_id}/frame/{frame}/thumb")
    def job_frame_thumb(job_id: str, frame: int):
        # Скраб-превью очереди: миниатюра КОНКРЕТНОГО кадра по номеру. В отличие
        # от /preview (последний готовый кадр) — всегда уменьшенная (скраб грузит
        # до 10 кадров, полноразмер тяжело). С B35 этот же роут кормит превью
        # окна задачи (наведение/фиксация кадра на карте кадров) — отсюда и
        # выбор размера 512px, общий с /preview. Нерендеренный/EXR/битый кадр →
        # 404, фронт показывает плейсхолдер. Кэш в том же каталоге, что и /preview.
        _job_or_404(job_id)
        row = next((f for f in qm.db.frames(job_id)
                    if f["frame"] == frame and f["status"] == "DONE"
                    and f["output_file"]), None)
        if not row:
            raise HTTPException(404, "Кадр не готов")
        # Task 6: приоритет миниатюре, которую сам записал Blender при рендере
        blender_jpg = Path(qm.data_dir) / "previews" / f"{job_id}_{frame}.jpg"
        if blender_jpg.exists():
            return FileResponse(blender_jpg)
        src = Path(row["output_file"])
        ext = src.suffix.lower()
        if ext == ".exr":
            raise HTTPException(415, "Превью недоступно для EXR")
        if not src.exists():
            raise HTTPException(404, "Файл кадра не найден")
        cache = (Path(qm.data_dir) / "previews" /
                 f"{job_id}_{frame}_thumb512_{int(row['finished_at'] or 0)}.png")
        if not cache.exists():
            from PIL import Image
            img = Image.open(src).convert("RGB")
            img.thumbnail((512, 512))
            _save_cache_png(img, cache)
        return FileResponse(cache)

    @app.get("/api/jobs/{job_id}/log", response_class=PlainTextResponse)
    def job_log(job_id: str,
                tail_bytes: int = Query(64 * 1024, ge=1, le=1024 * 1024)):
        # только хвост: модалка задачи опрашивает лог каждые 2 с, а на часовом
        # рендере он вырастает до десятков МБ — отдавать файл целиком значило бы
        # гонять эти мегабайты по кругу и читать их в event loop
        _job_or_404(job_id)
        log = Path(qm.data_dir) / "logs" / f"{job_id}.log"
        if not log.exists():
            return ""
        with open(log, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            if size > tail_bytes:
                f.seek(size - tail_bytes)
                f.readline()  # выбрасываем обрезанную посередине первую строку
            else:
                f.seek(0)
            return f.read().decode("utf-8", errors="replace")

    @app.post("/api/render")
    def set_render(body: RenderIn):
        if getattr(app.state, "update_restarting", False):
            raise HTTPException(409, "Приложение перезапускается после обновления")
        qm.set_render_on(body.on)
        return {"on": qm.render_on}

    @app.post("/api/peers/{node_id}/render")
    def peer_render(node_id: str, body: RenderIn, request: Request):
        # Прокси адресной команды: фронт остаётся same-origin, а реестр пиров и
        # проверки живут здесь.
        peer = next((p for p in qm.db.peers() if p["node_id"] == node_id), None)
        if peer is None:
            raise HTTPException(404, "Узел неизвестен")
        if peer["last_seen"] <= time.time() - PEER_ONLINE_S:
            raise HTTPException(503, "Узел офлайн")
        if getattr(request.app.state, "network_guard", False) and not peer_compatible(peer):
            raise HTTPException(409, "Узел несовместим или код фермы не совпадает")
        transport = request.app.state.net.transport
        if transport is None:
            raise HTTPException(503, "Сеть недоступна")
        try:
            on = transport.set_peer_render(peer, body.on)
        except PeerError as e:
            # 4xx приёмника осмысленны — показываем как есть. 5xx и «ответа не
            # было» — это сбой доставки, а не решение узла, поэтому 502. Старый
            # билд без /api/net/render отдаст 404: говорим об этом по-русски,
            # иначе UI покажет чужое "Not Found" под тем же кодом, что и наш
            # собственный «Узел неизвестен».
            if e.status == 404:
                raise HTTPException(
                    502, "Узел не поддерживает удалённое управление") from e
            status = e.status if 400 <= e.status < 500 else 502
            raise HTTPException(status, e.detail) from e
        return {"on": on}

    @app.get("/api/settings")
    def get_settings():
        return config.load_settings()

    @app.put("/api/settings")
    def put_settings(body: dict):
        settings = config.load_settings()
        if "farm_secret" in body and (not isinstance(body["farm_secret"], str) or len(body["farm_secret"]) > 256):
            raise HTTPException(400, "Код фермы должен быть строкой длиной до 256 символов")
        if "render_device" in body and not render_device.valid_device(body["render_device"]):
            raise HTTPException(400, "Недопустимое устройство рендера")
        settings.update(body)
        config.save_settings(settings)
        # подробные логи включаются на лету, без перезапуска
        applog.apply_level(bool(settings.get("debug_log")))
        return settings

    # --- диагностика и обновление (спека 2026-09-21) ---

    def _self_id() -> str | None:
        # в build_app qm.node_id и net.node_id совпадают; в облегчённых
        # тестовых приложениях id живёт только у NetworkService
        net = getattr(app.state, "net", None)
        return qm.node_id or (net.node_id if net is not None else None)

    def _node_meta() -> dict:
        return {"node_id": _self_id(), "name": sysinfo.node_info()["name"],
                "app_version": config.APP_VERSION,
                "debug_log": bool(config.load_settings().get("debug_log")),
                "rendering": qm._active_job_id is not None}

    @app.get("/api/net/logs")
    def net_logs():
        # межузловой: бандл логов этого узла для сбора с рабочей машины
        data = diag.build_log_bundle(config.data_dir(), _node_meta())
        return Response(content=data, media_type="application/zip")

    def _current_network_peer(old):
        if not getattr(app.state, "network_guard", False):
            return old
        peer = next((p for p in qm.db.peers() if p["node_id"] == old["node_id"]
                     and peer_compatible(p) and p["last_seen"] > time.time() - 10), None)
        if peer is None:
            raise RuntimeError("Узел несовместим, офлайн или код фермы не совпадает")
        return peer

    def _targets(node_ids: list[str]) -> list[dict]:
        """[{node_id, name, peer|None}] по выбранным id; «эта машина» —
        peer=None. Неизвестный id — 404, чтобы фронт не молчал."""
        peers = {p["node_id"]: p for p in qm.db.peers()}
        out = []
        self_id = _self_id()
        for nid in node_ids:
            if nid == self_id:
                out.append({"node_id": nid, "name": sysinfo.node_info()["name"],
                            "peer": None})
            elif nid in peers:
                out.append({"node_id": nid, "name": peers[nid]["name"],
                            "peer": peers[nid]})
            else:
                raise HTTPException(404, f"Узел неизвестен: {nid}")
        return out

    @app.post("/api/logs/collect")
    async def logs_collect(body: NodeIdsIn):
        if not body.node_ids:
            raise HTTPException(400, "Не выбрано ни одной машины")
        targets = _targets(body.node_ids)

        def fetch(t: dict) -> bytes:
            if t["peer"] is None:
                return diag.build_log_bundle(config.data_dir(), _node_meta())
            p = _current_network_peer(t["peer"])
            url = f"http://{p['address']}:{p['api_port']}/api/net/logs"
            r = httpx.get(url, timeout=30.0, auth=FarmAuth())
            if r.status_code == 404:
                raise RuntimeError("узел старой версии — не отдаёт логи")
            r.raise_for_status()
            return r.content

        path, results = await asyncio.to_thread(
            diag.collect_bundles, config.data_dir() / "log-bundles", targets, fetch)
        log.info("бандл логов собран: %s (%s)", path,
                 ", ".join(f"{r['name']}={'ok' if r['ok'] else 'ERR'}" for r in results))
        return {"path": str(path), "dir": str(path.parent), "results": results}

    def _apply_update_locally(payload: bytes, sha256: str, version: str) -> None:
        """Подменить exe и перезапуститься. Ошибки — UpdateError (400 у
        вызывающего). После успеха процесс завершится через ~1 с."""
        exe = updater.exe_path()
        if exe is None:
            raise updater.UpdateError(
                "узел запущен не из exe-сборки — обновлять нечего")
        if qm._active_job_id is not None:
            raise updater.UpdateError("узел сейчас рендерит — обновление отложено")
        if getattr(app.state, "update_restarting", False):
            raise updater.UpdateError("Приложение уже перезапускается после обновления")
        updater.stage_and_swap(exe, payload, sha256)
        log.info("exe обновлён до %s (%s байт), перезапуск", version, len(payload))
        try:
            helper = updater.spawn_relauncher(exe)
        except OSError:
            # Замена уже произошла, но продолжать работу из старого exe нельзя.
            # При отказе запуска помощника возвращаем прежний exe на диск.
            os.replace(updater.old_path(exe), exe)
            raise updater.UpdateError("Не удалось запустить обновлённое приложение")
        app.state.update_restarting = True
        # Вызывается синхронно на event loop: между проверкой простоя и подменой
        # очередь не может взять новый кадр. Не даём ей стартовать и за секунду до выхода.
        qm.set_render_on(False)
        qm.stop()

        def _exit():
            time.sleep(1.0)  # дать ответу уйти клиенту
            # диагностика: жив ли помощник к моменту нашего выхода
            log.info("выход после обновления; помощник pid %s: %s", helper.pid,
                     "жив" if helper.poll() is None else f"умер, код {helper.returncode}")
            # app.state.exit_process — инжектируемый выход (тесты подменяют
            # на no-op: поток живёт дольше monkeypatch и настоящий os._exit
            # убил бы pytest); по умолчанию — как «Выход» из трея
            getattr(app.state, "exit_process", _exit_process)()
        threading.Thread(target=_exit, daemon=True).start()

    def _exit_process() -> None:
        qm.stop()
        os._exit(0)

    def update_idle():
        return (qm._active_job_id is None and not getattr(app.state, "update_restarting", False)
                and not any(j["status"] == "RENDERING" or
                            (j["status"] == "ANALYZING" and j.get("owner_id") in (None, qm.node_id))
                            for j in qm.db.list_jobs()))

    updates = release_updates.ReleaseUpdates(
        idle=update_idle, supported=updater.is_onefile,
        emit=lambda status: qm.bus.emit({"type": "updates", "updates": status}))
    app.state.release_updates = updates

    @app.get("/api/updates")
    def update_status():
        return updates.snapshot()

    @app.post("/api/updates/check")
    async def check_updates():
        if getattr(app.state, "update_restarting", False):
            return updates.snapshot()
        return await asyncio.to_thread(updates.check)

    @app.post("/api/updates/install")
    async def install_update():
        if getattr(app.state, "update_restarting", False):
            raise HTTPException(409, "Приложение уже перезапускается после обновления")
        try:
            payload, sha256, version = await asyncio.to_thread(updates.download)
            # Загрузка могла занять время; повторный gate на том же event loop,
            # где выбираются задачи, закрывает гонку «начался рендер во время скачивания».
            if not update_idle():
                raise updater.UpdateError("Есть активные задачи — дождитесь завершения рендера и анализа")
            _apply_update_locally(payload, sha256, version)
            updates.restarting()
            return updates.snapshot()
        except updater.UpdateError as exc:
            updates.installation_failed(str(exc))
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/net/update")
    async def net_update(request: Request, sha256: str = Query(...),
                         version: str = Query("")):
        # межузловой приём нового exe (сырое тело, как /api/net/frame).
        # Подпись и протокол проверяет NetworkGuard до вызова роута.
        payload = await request.body()
        try:
            _apply_update_locally(payload, sha256, version)
        except updater.UpdateError as e:
            if "рендерит" in str(e):
                raise HTTPException(409, str(e)) from e
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "version": version}

    @app.post("/api/deploy")
    async def deploy(body: NodeIdsIn):
        """Разослать СВОЙ exe выбранным узлам; «эта машина» — последней,
        после ответов остальных (иначе процесс умрёт, не разослав)."""
        if not body.node_ids:
            raise HTTPException(400, "Не выбрано ни одной машины")
        exe = updater.exe_path()
        if exe is None:
            raise HTTPException(400, "Эта машина запущена не из exe-сборки — "
                                     "разворачивать нечего")
        if not updater.is_onefile():
            # onedir-exe без папки _internal на приёмнике не запустится
            raise HTTPException(400, "Разворачивать можно только onefile-сборку "
                                     "(build-release.ps1), а не dist\\OctoRender")
        targets = _targets(body.node_ids)
        payload = await asyncio.to_thread(exe.read_bytes)
        sha256 = hashlib.sha256(payload).hexdigest()
        version = config.APP_VERSION
        results = []
        self_target = None
        for t in targets:
            if t["peer"] is None:
                self_target = t
                continue
            p = t["peer"]
            url = (f"http://{p['address']}:{p['api_port']}/api/net/update"
                   f"?sha256={sha256}&version={version}")
            try:
                p = _current_network_peer(p)
                url = (f"http://{p['address']}:{p['api_port']}/api/net/update"
                       f"?sha256={sha256}&version={version}")
                r = await asyncio.to_thread(
                    httpx.post, url, content=payload, timeout=180.0,
                    auth=FarmAuth())
                if r.status_code == 404:
                    raise RuntimeError("узел старой версии — не принимает обновление")
                if r.status_code >= 400:
                    try:
                        detail = r.json().get("detail")
                    except ValueError:
                        detail = None
                    raise RuntimeError(detail or r.text or f"HTTP {r.status_code}")
                results.append({"node_id": t["node_id"], "name": t["name"],
                                "ok": True, "error": None})
                log.info("обновление %s отправлено узлу %s", version, t["name"])
            except Exception as e:
                msg = str(e) or e.__class__.__name__
                results.append({"node_id": t["node_id"], "name": t["name"],
                                "ok": False, "error": msg})
                log.warning("обновление узлу %s не удалось: %s", t["name"], msg)
        if self_target is not None:
            try:
                _apply_update_locally(payload, sha256, version)
                results.append({"node_id": self_target["node_id"],
                                "name": self_target["name"], "ok": True,
                                "error": None, "restarting": True})
            except updater.UpdateError as e:
                results.append({"node_id": self_target["node_id"],
                                "name": self_target["name"], "ok": False,
                                "error": str(e)})
        return {"version": version, "results": results}

    @app.get("/api/blenders")
    def blenders():
        return get_blenders()

    @app.post("/api/blenders/scan")
    def blenders_scan():
        return rescan_blenders()

    @app.get("/api/blenders/render-devices")
    def blender_render_devices():
        if not get_blenders():
            return []
        try:
            return render_device.detect_devices(qm.resolve_blender(None))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            log.warning("Не удалось определить устройства Cycles: %s", type(exc).__name__)
            raise HTTPException(503, "Не удалось получить список устройств Cycles") from exc

    @app.get("/api/node")
    def node():
        return sysinfo.node_info()

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"type": "state", **state()})
        ws_clients.add(ws)
        try:
            while True:
                await ws.receive_text()  # держим соединение, входящее игнорируем
        except WebSocketDisconnect:
            ws_clients.discard(ws)

    return app


def build_reingest(db: Database, cache: FileCache):
    """#1: строит `reingest(sha256) -> bool` — попытку восстановить
    вытесненный из кэша файл прямо из исходников на диске владельца задачи.

    Обходит все задачи, ищет в их `manifest_json` запись с этим sha256,
    восстанавливает абсолютный путь исходника (элемент 0 манифеста — blend задачи:
    упакованная копия (packed_blend_path), если она есть, иначе оригинал;
    остальные — relpath относительно папки blend-файла)
    и переингестит его. True только если после этого файл действительно
    лежит в кэше под тем же sha256 (источник не изменился с момента
    анализа) — если исходник успел измениться, ingest() посчитает другой
    хэш, has(sha256) останется False, и это честный отказ: задачу заново
    проанализирует владелец позже, а не отдаст здесь чужие байты под
    старым именем.
    """
    def reingest(sha256: str) -> bool:
        for job in db.list_jobs():
            manifest_json = job.get("manifest_json")
            if not manifest_json:
                continue
            try:
                manifest = json.loads(manifest_json)
            except (ValueError, TypeError):
                continue
            for i, entry in enumerate(manifest):
                if entry.get("sha256") != sha256:
                    continue
                blend_path = Path(job["blend_path"])
                if i == 0:
                    # у упакованной задачи нулевой элемент — копия, не оригинал
                    # (хэш оригинала не совпал бы, задача стала бы недоставляемой)
                    src = Path(job.get("packed_blend_path") or job["blend_path"])
                else:
                    src = blend_path.parent / entry["relpath"]
                try:
                    cache.ingest(src)
                except OSError:
                    return False
                return cache.has(sha256)
        return False
    return reingest


def version_matches(candidate: str, mm: str) -> bool:
    return candidate == mm or candidate.startswith(mm + ".")


def resolve_blender_path(blenders: list[dict], blender_id: str | None) -> str:
    """Путь к Blender для задачи. Точное совпадение id, иначе — любая сборка той
    же maj.min (id мог устареть: обновили 5.2.1 -> 5.2.2).

    Полное отсутствие нужной версии — ОШИБКА, а не повод взять самую новую:
    молча отрендерить задачу под Blender 3.6 в 5.2 значит тихо испортить
    результат, потому что движки, ноды и дефолты меняются между мажорами.
    Исключение ловит run_loop и штатно переводит СВОЮ задачу в ERROR."""
    for b in blenders:
        if b["id"] == blender_id:
            return b["path"]
    if blender_id:
        mm = worker.blender_mm(blender_id)
        if mm:
            for b in blenders:
                if version_matches(b["version"], mm):
                    return b["path"]
            raise RuntimeError(
                f"Не найден Blender версии {mm} для этой задачи — установите "
                "эту версию или выберите другую в настройках задачи")
    default = blender_versions.pick_default(blenders, None)
    if not default:
        raise RuntimeError("Не найден ни один Blender")
    return default["path"]


def build_app() -> FastAPI:
    data = config.data_dir()
    applog.setup(data)
    settings = config.load_settings()
    node_id = identity.get_node_id()
    db = Database(data / "rman.sqlite3", node_id=node_id)
    # пиры и tombstone не чистились никогда: мёртвый узел висел в «Воркерах»
    # вечно, а каждая удалённая задача ехала в КАЖДОМ снапшоте анти-энтропии
    db.purge_stale(peers_older_than_s=7 * 86400,
                   tombstones_older_than_s=30 * 86400)
    blenders_dir = data / "blenders"
    blenders_cache = blender_versions.scan(settings.get("extra_blender_paths", []),
                                           cached_dir=blenders_dir)

    def get_blenders() -> list[dict]:
        return blenders_cache

    def rescan_blenders() -> list[dict]:
        nonlocal blenders_cache
        s = config.load_settings()
        blenders_cache = blender_versions.scan(s.get("extra_blender_paths", []),
                                               cached_dir=blenders_dir)
        return blenders_cache

    def resolve_blender(blender_id: str | None) -> str:
        return resolve_blender_path(blenders_cache, blender_id)

    def probe_blend(blend_path: str) -> dict:
        exe = resolve_blender(None)
        return blend_probe.run_probe(exe, blend_path)

    def pack_blend(blend_path: str, out_path: str) -> None:
        exe = resolve_blender(None)
        blend_pack.run_pack(exe, blend_path, out_path)

    def suggest_blender(file_version: str | None) -> str | None:
        b = blender_versions.pick_default(blenders_cache, file_version)
        return b["id"] if b else None

    def online() -> bool:
        # каждый вызов — свежие settings (тумблер в UI меняется на лету, без
        # перезапуска планировщика)
        return bool(config.load_settings().get("net_online", True))

    def network_peers():
        return compatible_peers(db.peers())

    def blender_available(version: str | None) -> bool:
        # версия задачи неизвестна (например, blender_id не подобрался при
        # анализе) — гейт её не блокирует, отказ будет позже на попытке
        # подготовки (Task 5)
        if not version:
            return True
        mm = ".".join(version.split(".")[:2])
        if any(version_matches(b["version"], mm) for b in blenders_cache):
            return True
        now = time.time()
        ttl = float(config.load_settings().get("claim_ttl_s", 60))
        for p in network_peers():
            if p["last_seen"] < now - ttl:
                continue
            try:
                status = json.loads(p.get("status_json") or "{}")
            except (ValueError, TypeError):
                continue
            if any(version_matches(v, mm) for v in (status.get("blenders") or [])):
                return True
        return False

    def ensure_blender(version: str, blenders_dir_: Path, cache_, peers: list[dict]):
        # сперва уже установленный/кэшированный Blender этой maj.min локально —
        # незачем тянуть портативную сборку с пира, если версия и так есть
        mm = ".".join(version.split(".")[:2])
        local = next((b for b in get_blenders()
                      if version_matches(b["version"], mm)), None)
        if local:
            return Path(local["path"])
        return blender_sync.ensure_blender(version, blenders_dir_, cache_, peers)

    cache_limit = int(float(settings.get("cache_limit_gb", 20)) * 1024**3)
    cache = FileCache(db, data / "cache" / "files", cache_limit)
    qm = QueueManager(db, data_dir=data, resolve_blender=resolve_blender,
                      probe=probe_blend, pack=pack_blend,
                      suggest_blender=suggest_blender,
                      node_id=node_id, ingest_file=cache.ingest,
                      online=online, blender_available=blender_available,
                      cache=cache, peers_provider=network_peers,
                      peer_allowed=lambda nid: any(p["node_id"] == nid for p in network_peers()),
                      blenders_dir=blenders_dir,
                      ensure_blender=ensure_blender, keep_awake=power.keep_awake)
    qm._delivery_grace_s = float(settings.get("delivery_grace_s", 600))
    qm._prepare_timeout_s = float(settings.get("prepare_timeout_s", 900))
    qm.delivery = delivery.DeliveryQueue(
        db, data, node_id, on_drop=qm._stop_foreign_job,
        resolve_peer=lambda old: next((p for p in network_peers()
                                      if p["node_id"] == old.get("node_id")), None))
    qm.delivery.start()
    claims = ClaimsRuntime(db, node_id, qm.bus,
                           ttl_s=float(settings.get("claim_ttl_s", 60)))
    claims.peer_allowed = lambda nid: any(p["node_id"] == nid for p in network_peers())
    qm.claims = claims
    net = NetworkService(db, qm, node_id, HttpTransport(db), claims=claims,
                         online=online)
    net.attach()
    claims.start()  # независимый свип-поток — не завязан на run_loop очереди
    # автозапуска рендера при старте нет: render_on — локальное состояние узла,
    # живёт только в памяти. Осмысленный вариант «начинать по расписанию» —
    # задача B4 бэклога; чинить прежний мёртвый ключ незачем.
    app = create_app(qm, get_blenders, rescan_blenders)
    app.state.qm = qm
    app.state.get_blenders = get_blenders
    app.state.net = net
    app.state.cache = cache
    app.state.reingest = build_reingest(db, cache)
    app.state.blenders_dir = blenders_dir
    app.state.network_guard = True
    install_network_guard(app)
    return app


def mount_frontend(app: FastAPI, dist_dir: Path) -> None:
    from fastapi.staticfiles import StaticFiles
    if dist_dir.exists():
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="static")
