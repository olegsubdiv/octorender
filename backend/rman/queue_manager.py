import asyncio
import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from . import blend_pack
from . import blend_probe
from .applog import log
from .db import Database
from .models import FrameStatus, JobStatus
from .net import blender_sync
from .net.worker import prepare_remote_job
from .renderer import RenderProcess, build_args, ext_for_format
from . import render_script
from . import tokens
from . import variant_script

VIDEO_FORMATS = {"FFMPEG", "AVI_JPEG", "AVI_RAW"}

# максимум заходов Blender за один _run_job на добор дыр (кадров, освободившихся
# по ходу прохода) — защита от вечного цикла на стабильно не рендерящемся кадре
MAX_RENDER_PASSES = 5
INCOMPLETE_PASS_ERROR = "процесс завершился, но остались неотрендеренные кадры"


class VariantError(Exception):
    """Отказ create_variants (B5). status — HTTP-код, который должен уйти в
    ответе; api.py ловит это исключение и переводит в HTTPException — тот же
    приём, что и PeerError в net/http_transport.py, чтобы бизнес-логика (какая
    именно комбинация гейтов сработала) жила в одном месте — в queue_manager,
    а не дублировалась в роуте."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def build_manifest(blend_path: str, deps: list[str],
                    ingest: Callable[[Path], str]) -> tuple[list[dict], list[str]]:
    """Манифест зависимостей blend-файла для отправки в сеть (спека 2B):
    blend-файл всегда первый; //-пути разрешаются относительно blend-файла;
    абсолютные пути, пути вне папки проекта, отсутствующие и уже учтённые
    (дубликаты) файлы в манифест не входят — только предупреждение
    (задача с предупреждениями в сеть не едет)."""
    warnings: list[str] = []
    manifest: list[dict] = []
    seen: set[str] = set()

    def add(path: Path, relpath: str) -> None:
        # ingest (хэширование/кэш) может упасть на реальной ФС (файл занят,
        # нет прав и т.п.) — это не должно рушить весь анализ задачи
        try:
            manifest.append({"relpath": relpath, "sha256": ingest(path),
                             "size": path.stat().st_size})
        except Exception:
            warnings.append(f"Не удалось прочитать файл: {path}")

    blend = Path(blend_path)
    add(blend, blend.name)
    base = blend.parent.resolve()
    for dep in deps:
        if dep.startswith("//"):
            relpath = dep[2:].lstrip("/\\")
        elif dep.startswith(("/", "\\")) or (len(dep) > 1 and dep[1] == ":"):
            warnings.append(f"Абсолютный путь: {dep}")
            continue
        else:
            relpath = dep
        full = (base / relpath).resolve()
        # //-путь с ".." или переданный дублёром движка (пакинг, симлинки) может
        # указывать за пределы папки проекта — такой файл в сеть не отправляем
        if not full.is_relative_to(base):
            warnings.append(f"Путь выходит за папку проекта: {dep}")
            continue
        if not full.is_file():
            warnings.append(f"Файл не найден: {dep}")
            continue
        key = str(full)
        if key in seen:
            continue  # тот же файл уже добавлен другим dep-путём — не дублируем
        seen.add(key)
        add(full, relpath)
    return manifest, warnings


def format_frame_ranges(frames: list[int]) -> str:
    """«340, 342–344» из отсортированного списка номеров — чтобы сообщение об
    ошибке не превращалось в простыню из сотен номеров."""
    if not frames:
        return ""
    out, start, prev = [], frames[0], frames[0]
    for f in frames[1:]:
        if f == prev + 1:
            prev = f
            continue
        out.append(str(start) if start == prev else f"{start}–{prev}")
        start = prev = f
    out.append(str(start) if start == prev else f"{start}–{prev}")
    return ", ".join(out)


def output_dir_for(blend_path: str, output_path: str | None) -> Path | None:
    """Каталог, куда лягут кадры: //-пути Blender относительны blend-файлу;
    хвост без завершающего разделителя — префикс имени файла."""
    if not output_path:
        return None
    p = output_path
    is_dir = p.endswith(("/", "\\"))  # до Path: он съедает завершающий слэш
    if p.startswith("//"):
        p = str(Path(blend_path).parent / p[2:].lstrip("/\\"))
    return Path(p) if is_dir else Path(p).parent


class EventBus:
    def __init__(self):
        self._subs: list[Callable[[dict], None]] = []

    def subscribe(self, cb): self._subs.append(cb)

    def unsubscribe(self, cb):
        if cb in self._subs:
            self._subs.remove(cb)

    def emit(self, event: dict):
        for cb in list(self._subs):
            try:
                cb(event)
            except Exception:
                log.warning("подписчик шины упал на событии %s",
                            event.get("type"), exc_info=True)


class QueueManager:
    def __init__(self, db: Database, data_dir: Path,
                 resolve_blender: Callable[[str | None], str],
                 runner_factory=None, probe=None, pack=None, suggest_blender=None,
                 node_id: str | None = None, ingest_file=None,
                 online: Callable[[], bool] = lambda: False,
                 blender_available: Callable[[str | None], bool] = lambda version: True,
                 cache=None, peers_provider: Callable[[], list[dict]] = lambda: [],
                 peer_allowed: Callable[[str], bool] = lambda nid: True,
                 blenders_dir: Path | None = None, ensure_blender=None,
                 max_concurrent_analysis: int = 2,
                 keep_awake: Callable[[bool], None] | None = None):
        self.db = db
        self.data_dir = Path(data_dir)
        self.resolve_blender = resolve_blender
        self.runner_factory = runner_factory or RenderProcess
        self.probe = probe
        self.pack = pack
        self.suggest_blender = suggest_blender or (lambda v: None)
        self.node_id = node_id
        self.ingest_file = ingest_file or self._default_ingest
        # online — главный гейт онлайн/локального режима (в локальном режиме
        # узел не анонсирует/не вещает/не гоняет анти-энтропию); вместе с
        # доступностью нужной версии Blender гейтит подбор чужих задач в
        # _next_job. Заглушки по умолчанию сохраняют старое поведение
        # (чужих задач никогда не берём).
        self.online = online
        self.blender_available = blender_available
        # подготовка чужой задачи (Task 5): кэш файлов, поставщик пиров, каталог
        # портативных сборок Blender и функция «обеспечить версию» (по умолчанию
        # тянет с пира; api.build_app оборачивает её проверкой локальной установки)
        self.cache = cache
        self.peers_provider = peers_provider
        self.peer_allowed = peer_allowed
        self.blenders_dir = Path(blenders_dir) if blenders_dir else self.data_dir / "blenders"
        self.ensure_blender = ensure_blender or blender_sync.ensure_blender
        # B1: запрет сна системы на время работы (power.keep_awake в проде,
        # no-op в тестах). Звать только из потока event loop — см. power.py
        self.keep_awake = keep_awake or (lambda on: None)
        self.bus = EventBus()
        # Анализ (probe/упаковка) поднимает ПОЛНОЦЕННЫЙ Blender с загрузкой всей
        # сцены — сотни МБ на файл. Без лимита перетаскивание N файлов породило бы
        # N одновременных Blender'ов и посадило бы машину (лишние ждут слот,
        # задача честно остаётся в ANALYZING).
        self._analysis_slots = threading.BoundedSemaphore(max_concurrent_analysis)
        self._running = False
        self._stopped = False
        self._active_runner = None
        self._active_job_id: str | None = None
        self._pause_requested = False
        self._cancel_requested = False
        self._preempt_requested = False
        self._current_frame = None
        self.claims = None  # ClaimsRuntime | None — проставляется при wiring (api.build_app)
        # момент, когда МЫ впервые увидели чужой DONE-кадр без файла. Опорное
        # время своё, а не finished_at из кадра: тот приходит с часов другой
        # машины, и перекос сделал бы таймаут произвольным.
        self._awaiting_delivery: dict[tuple[str, int], float] = {}
        self._delivery_grace_s = 600.0
        # верхняя граница подготовки чужой задачи: run_loop ждёт её встроенно,
        # и без предела зависшее скачивание останавливало рендер узла целиком
        self._prepare_timeout_s = 900.0
        # чужая задача, чью подготовку/рендер не удалось начать — локально
        # пропускается на некоторое время (наполняется в Task 5), чтобы
        # планировщик не крутился на ней бесконечно на этом узле
        self._skip_until: dict[str, float] = {}
        self._gate_reasons: dict[str, str | None] = {}  # debug-лог гейтов
        # чужая задача, чью подготовку не удалось начать, локально пропускается
        # на это окно (у других узлов может получиться) — НЕ ERROR в реплике
        self._foreign_skip_s = 60.0
        # фаза локальной подготовки чужой задачи («Получение Blender…» и т.п.) —
        # отдаётся в job_out активной задачи как local_phase (только этот узел)
        self._phase: str | None = None
        # фазы фонового анализа («упаковка ресурсов…») по job_id: _phase
        # привязан к активной РЕНДЕР-задаче, а анализ идёт в своём потоке
        # и параллельно рендеру другой задачи — потому отдельный оверлей
        self._analysis_phase: dict[str, str] = {}
        # троттлинг фонового добивания своих RENDERING-задач (свип зовётся
        # на каждой итерации run_loop, реальная работа — не чаще раза в 2 с)
        self._last_completion_sweep = 0.0
        # owner_completion_check зовётся конкурентно (пул доставки + idle-свип);
        # он двухфазный (прочитать все-DONE → закрыть) — без сериализации два
        # потока могут закрыть задачу DONE, пока третий откатил кадр в PENDING
        self._completion_lock = threading.RLock()
        # recovery: прерванные рендеры -> QUEUED, зависшие кадры -> PENDING
        for job in self.db.list_jobs():
            if job["status"] == JobStatus.RENDERING.value:
                self.db.update_job(job["id"], status=JobStatus.QUEUED.value)
                for f in self.db.frames(job["id"]):
                    if f["status"] == FrameStatus.RENDERING.value:
                        self.db.update_frame(job["id"], f["frame"],
                                             status=FrameStatus.PENDING.value)
                if job["owner_id"] in (None, self.node_id):
                    self._record_existing_frames(job["id"])
                    self.owner_completion_check(job["id"])
        # сироты packed-копий и рабочих папок: задача удалена, пока сервис был
        # выключен. Плюс .tmp-огрызки упаковки, оборванной смертью процесса.
        try:
            ids = {j["id"] for j in self.db.list_jobs()}
            for p in (self.data_dir / "packed").glob("*.blend"):
                if p.stem not in ids:
                    p.unlink()
            for p in (self.data_dir / "packed").glob("*.blend.tmp"):
                p.unlink()
            for d in (self.data_dir / "work").glob("*"):
                if d.is_dir() and d.name not in ids:
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass

    @staticmethod
    def _default_ingest(path: Path) -> str:
        """Хэш без кэша (кэширующий ingest — 2B Task 3); стримит блоками по
        1 МБ, чтобы не грузить в память крупные текстуры/файлы."""
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()

    # --- публичное API ---

    @property
    def render_on(self) -> bool:
        return self._running

    def set_render_on(self, on: bool) -> None:
        log.info("тумблер рендера: %s (активная задача %s)",
                 "вкл" if on else "выкл", self._active_job_id)
        self._running = on
        # локальный стоп: глушим активный рендер; статус своей задачи вернётся
        # в QUEUED в finally _run_job. Авто-resume прерванных больше
        # нет — их поднимает пользователь или recovery при старте.
        if not on and self._active_runner:
            self._pause_requested = True
            self._active_runner.kill()
        self.bus.emit({"type": "queue_update", "running": on})

    def add_job(self, blend_path: str) -> dict:
        job = self.db.create_job_analyzing(blend_path)
        self.db.update_job(job["id"], _from_network=True, owner_id=self.node_id)
        self._emit_job(job["id"])
        threading.Thread(target=self._analyze_job, args=(job["id"],),
                         daemon=True).start()
        return job

    def _analyze_job(self, job_id: str) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return
        # ждём свободный слот: анализ поднимает полноценный Blender, и N файлов
        # разом положили бы машину. Пока ждём — задача честно в ANALYZING.
        with self._analysis_slots:
            job = self.db.get_job(job_id)
            if not job:
                return  # удалили, пока стояли в очереди за слотом
            self._analyze_job_slotted(job_id, job)

    def _analyze_job_slotted(self, job_id: str, job: dict) -> None:
        try:
            data = self.probe(job["blend_path"])
            scenes = data.get("scenes") or []
            if not scenes:
                self._analysis_error(job_id, "в файле нет сцен")
                return
            active = next(
                (s for s in scenes if s["name"] == data.get("active_scene")), scenes[0])
            if active["file_format"] in VIDEO_FORMATS:
                self._analysis_error(
                    job_id, "Видео-формат вывода не поддерживается — переключите "
                            "сцену на секвенцию кадров (PNG/EXR)")
                return
            if not self.db.get_job(job_id):  # удалили за время анализа
                return
            self.db.update_job(
                job_id, scene=active["name"], frame_start=active["frame_start"],
                frame_end=active["frame_end"],
                scenes_json=json.dumps(scenes, ensure_ascii=False),
                file_format=active["file_format"], engine=active["engine"],
                blender_id=self.suggest_blender(data.get("file_version")))
            self.db.replace_frames(job_id, active["frame_start"], active["frame_end"])
            manifest, warnings = build_manifest(
                job["blend_path"], data.get("deps") or [], self.ingest_file)
            if active.get("file_outputs"):
                # Task 8: ноды File Output композитора пишут файлы, которые
                # воркер владельцу не отдаёт — задача остаётся локальной
                # (гейт уже стоит в _next_job: непустой warnings_json туда
                # не пускает), чтобы проходы не пропадали молча.
                warnings.append(self._FILE_OUTPUT_WARNING)
            if not active.get("composite_linked", True):
                # Task 8 (Important, фикс по ревью): основной выход композитора
                # не подключён — реальный вывод сцены (если он вообще есть)
                # идёт мимо render.filepath, а use_placeholder кладёт туда
                # только пустышки. Раньше это только отключало skip_existing
                # в _run_job молча — БЕЗ warnings_json задача с composite_linked
                # is False, но без File Output нод, спокойно уезжала в сеть, и
                # владелец с отключённым skip-existing перерендеривал готовые
                # кадры и кадры под живыми чужими клеймами. Варнинг держит
                # такую задачу локальной, как и File Output.
                warnings.append(self._COMPOSITE_UNLINKED_WARNING)
            manifest, warnings, packed_path = self._maybe_autopack(
                job_id, job["blend_path"], manifest, warnings)
            # C1 (пере-ревью): warnings здесь построен ЦЕЛИКОМ из probe+autopack
            # — варнинга доп. аргументов там взяться неоткуда, build_manifest
            # про extra_args ничего не знает. Без этой добавки пере-анализ
            # (напр. retry_job ERROR-задачи без scenes_json, у которой
            # extra_args уже стоит — поля в ERROR редактируемы) молча терял
            # варнинг: задача с валидным манифестом уезжала в сеть, и чужой
            # узел рендерил без аргументов неверные кадры.
            fresh_job = self.db.get_job(job_id)
            if fresh_job and (fresh_job["extra_args"] or "").strip():
                warnings = [*warnings, self._EXTRA_ARGS_WARNING]
            # B6: output_resolved — от ТОЙ ЖЕ свежей строки (fresh_job), что и
            # варнинг аргументов чуть выше, и по той же причине: output_override
            # мог поменяться, пока шёл анализ. Раскрытие — только у владельца;
            # воркер получит уже готовый output_resolved репликацией
            row = fresh_job or job
            tpl = row["output_override"]
            output_resolved = tokens.resolve(tpl, row) if tokens.has_tokens(tpl) else None
            # Манифест сохраняется ВСЕГДА (спека 2026-09-21), даже при путевых
            # варнингах — тогда он частичный (blend + найденные зависимости).
            # Раньше блокирующие варнинги его зануляли; теперь сеть закрывает
            # сам warnings_json (network_allowed), а галочка force_network
            # позволяет уехать в сеть с частичным манифестом — «хвосты»
            # (битые ссылки на давно удалённые текстуры) сцену не ломают.
            # статус QUEUED — последним, единым апдейтом с манифестом: он значит
            # «анализ полностью завершён», кадры и манифест уже на месте. Иначе
            # наблюдатель (или _next_job) может увидеть QUEUED-задачу без кадров
            self.db.update_job(
                job_id,
                manifest_json=json.dumps(manifest, ensure_ascii=False),
                warnings_json=(json.dumps(warnings, ensure_ascii=False)
                               if warnings else None),
                packed_blend_path=packed_path,
                status=JobStatus.QUEUED.value, error=None,
                output_resolved=output_resolved)
            self._emit_job(job_id)
            if self._record_existing_frames(job_id, publish=True):
                self._emit_job(job_id)
        except Exception as e:
            if isinstance(e, blend_probe.ProbeError) and e.details:
                msg = f"{e}: {e.details[-500:]}"
            else:
                msg = str(e)
            self._analysis_error(job_id, msg)

    # варнинги build_manifest, которые лечатся упаковкой ресурсов в файл;
    # «Файл не найден»/«Не удалось прочитать» упаковка не решает
    _PACKABLE_WARNINGS = ("Абсолютный путь: ", "Путь выходит за папку проекта: ")

    # Task 8: варнинг «сцена пишет File Output нодами» — упаковка ресурсов его
    # не лечит (дело не в путях зависимостей, а в структуре композитора).
    # Должен быть рядом с _PACKABLE_WARNINGS: без этого маркера, если рядом
    # есть ЕЩЁ И пакуемый варнинг (например, абсолютный путь), _maybe_autopack
    # ниже всё равно запускает упаковку (any() по _PACKABLE_WARNINGS видит
    # пакуемый варнинг) и на успехе подменяет warnings ЦЕЛИКОМ результатом
    # build_manifest от копии — та про File Output ничего не знает и молча
    # потеряла бы этот варнинг.
    _FILE_OUTPUT_WARNING = (
        "Композитор пишет файлы своими нодами (File Output) — "
        "задача рендерится только на этом ПК")
    # Task 8 (Important, фикс по ревью): основной выход композитора не
    # подключён — пропуск уже готовых кадров небезопасен (см. _run_job,
    # composite_linked -> skip_existing). Тоже неисправим упаковкой и по той
    # же причине должен пережить re-probe build_manifest в _maybe_autopack.
    _COMPOSITE_UNLINKED_WARNING = (
        "Основной выход композитора сцены не подключён — пропуск уже "
        "отрендеренных кадров отключён, задача рендерится только на этом ПК")
    # B7: задача с пользовательскими аргументами не должна уезжать на другие
    # узлы — воркер отрендерил бы её без аргументов и молча выдал не то.
    # Отдельного гейта не нужно: _next_job уже пропускает чужую задачу с
    # непустым warnings_json, а для СВОИХ задач проверки варнингов нет вовсе.
    _EXTRA_ARGS_WARNING = (
        "Заданы доп. аргументы командной строки — "
        "задача рендерится только на этом ПК")

    # ДВЕ РАЗНЫЕ РОЛИ, которые раньше совпадали случайно:
    # _SCENE_WARNINGS — выводимы из scenes_json, снимаются и пересчитываются
    #   при смене сцены (_scene_warnings_json);
    # _UNFIXABLE_WARNINGS — обязаны пережить re-probe в _maybe_autopack.
    # Варнинг аргументов входит ТОЛЬКО во вторую: он не сценовый, и если его
    # снять при смене сцены, обратно его никто не добавит.
    _SCENE_WARNINGS = (_FILE_OUTPUT_WARNING, _COMPOSITE_UNLINKED_WARNING)
    _UNFIXABLE_WARNINGS = _SCENE_WARNINGS + (_EXTRA_ARGS_WARNING,)

    @classmethod
    def network_allowed(cls, job: dict) -> bool:
        """Может ли ЧУЖОЙ узел взять задачу с точки зрения варнингов:
        без варнингов — да; с варнингами — если взведён force_network.
        Решение юзера 2026-09-21 (второй заход): галочка БЕЗ ОГОВОРОК —
        любые варнинги, включая _UNFIXABLE_WARNINGS. Цена известна и принята:
        File Output-файлы с воркера не приедут, extra_args не реплицируется —
        воркер рендерит без аргументов (подсказка галочки об этом говорит)."""
        raw = job.get("warnings_json")
        if not raw:
            return True
        if not json.loads(raw):
            return True
        return bool(job.get("force_network"))

    def _maybe_autopack(self, job_id, blend_path, manifest, warnings):
        """Спека 2026-07-22-auto-pack: при исправимых варнингах упаковать
        ресурсы в копию (оригинал не трогаем) и построить манифест от неё.
        Возвращает (manifest, warnings, packed_blend_path | None)."""
        if not warnings or self.pack is None:
            # прошлая упаковка могла оставить копию, а теперь она не нужна —
            # чистим, чтобы packed/ не копил устаревшие файлы до рестарта
            self._clear_packed(job_id)
            return manifest, warnings, None
        if not any(w.startswith(self._PACKABLE_WARNINGS) for w in warnings):
            self._clear_packed(job_id)
            return manifest, warnings, None
        # неисправимые упаковкой варнинги (Task 8) должны пережить процесс:
        # re-probe от build_manifest ниже строит warnings2 «с нуля» и про них
        # не знает — сохраняем и подмешиваем обратно в обеих ветках исхода.
        unfixable = [w for w in warnings if w in self._UNFIXABLE_WARNINGS]
        packed = self.data_dir / "packed" / f"{job_id}.blend"
        self._analysis_phase[job_id] = "упаковка ресурсов…"
        self._emit_job(job_id)
        tmp = packed.with_name(packed.name + ".tmp")
        try:
            packed.parent.mkdir(parents=True, exist_ok=True)
            # пакуем во временный файл и подменяем: смерть процесса посреди
            # упаковки иначе оставит обрезанный packed/{job_id}.blend
            self.pack(blend_path, str(tmp))
            os.replace(tmp, packed)
            data = self.probe(str(packed))
            manifest2, warnings2 = build_manifest(
                str(packed), data.get("deps") or [], self.ingest_file)
            if warnings2:
                # упаковка не всё решила — честно остаёмся локальными
                # с ОСТАТКОМ проблем (варнинги уже от копии) + неисправимые
                packed.unlink(missing_ok=True)
                return manifest, [*unfixable, *warnings2], None
            if unfixable:
                # путевые проблемы упаковка решила, но рядом остался
                # неисправимый варнинг — манифест валиден, но задача всё
                # равно local-only (warnings_json непустой держит гейт в
                # _next_job закрытым)
                return manifest2, unfixable, str(packed)
            return manifest2, [], str(packed)
        except Exception as e:
            packed.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)  # оборванная упаковка не оставляет огрызок
            if isinstance(e, blend_pack.PackError) and e.details:
                msg = f"{e}: {e.details[-300:]}"
            else:
                msg = str(e)
            return manifest, [*warnings, f"Автоупаковка не удалась: {msg}"], None
        finally:
            self._analysis_phase.pop(job_id, None)
            self._emit_job(job_id)

    def _analysis_error(self, job_id: str, msg: str) -> None:
        if not self.db.get_job(job_id):
            return
        self.db.update_job(job_id, status=JobStatus.ERROR.value, error=msg)
        self._emit_job(job_id)

    def set_job_enabled(self, job_id, enabled: bool) -> None:
        if enabled:
            # Воркеры должны знать о старых результатах ДО разрешения старта,
            # а не узнавать о них из skipped уже запущенного Blender владельца.
            self._record_existing_frames(job_id, publish=True)
            # монотонное 0->1: первое включение навсегда апрувит задачу —
            # approved чисто UI-флаг (планировщик его не смотрит), назад не
            # откатывается при последующих выключениях
            self.db.update_job(job_id, enabled=1, approved=1)
        else:
            self.db.update_job(job_id, enabled=0)
        if not enabled and job_id == self._active_job_id and self._active_runner:
            # немедленный стоп на этом узле; на других — из репликации
            # (service._maybe_stop_if_disabled). Кадр сохранён, задача → QUEUED.
            log.info("стоп рендера %s: снята галка «выполнять» локально", job_id[:8])
            self._pause_requested = True
            self._active_runner.kill()
        self._emit_job(job_id)

    def _record_existing_frames(self, job_id: str, publish: bool = False) -> int:
        """Подхватить реальные кадры владельца, включая рендер вне менеджера."""
        from .net.delivery import frame_file_stat, frame_filename, owner_output_location

        job = self.db.get_job(job_id)
        if job is None or job["owner_id"] not in (None, self.node_id):
            return 0
        scene = next((s for s in json.loads(job["scenes_json"] or "[]")
                      if s["name"] == job["scene"]), None)
        if scene is None or not scene.get("composite_linked", True):
            return 0
        template, out_dir = owner_output_location(self, job)
        found = 0
        for row in self.db.frames(job_id):
            frame = row["frame"]
            if self._active_job_id == job_id and self._current_frame == frame:
                continue  # начатый Blender файл ещё может быть неполным
            path = out_dir / frame_filename(template, frame, job["file_format"])
            done = row["status"] == FrameStatus.DONE.value
            if done and row["delivered"] and row["output_file"]:
                saved_path = Path(row["output_file"])
                if saved_path == path or (row["node_id"] in (None, self.node_id)
                                          and frame_file_stat(saved_path)):
                    continue
            info = frame_file_stat(path, verify_png=job["file_format"] == "PNG")
            if info is None:
                continue
            with self.db._lock:
                if self.db.get_job(job_id) != job or self.db.get_frame(job_id, frame) != row:
                    continue  # задача либо кадр изменились после проверки файла
                fields = {"output_file": str(path), "delivered": 1}
                if not done:
                    fields.update(status=FrameStatus.DONE.value, node_id=self.node_id,
                                  started_at=None, finished_at=info.st_mtime)
                self.db.update_frame(job_id, frame, **fields)
                found += 1
            if publish:
                self.bus.emit({"type": "frame_repl", "job_id": job_id, "frame": frame,
                               "fields": {**row, **fields}})
        if found:
            log.info("найдены существующие кадры %s: %s", job_id[:8], found)
        return found

    def _stop_foreign_job(self, job_id) -> None:
        # владелец сообщил: задача больше не наша (выключена/удалена).
        # Гасим активный рендер, если это она, и откладываем локально.
        if job_id == self._active_job_id and self._active_runner:
            log.info("стоп рендера %s: владелец снял задачу", job_id[:8])
            self._pause_requested = True
            self._active_runner.kill()
        self._skip_until[job_id] = time.time() + self._foreign_skip_s

    def cancel_job(self, job_id) -> None:
        if job_id == self._active_job_id:
            log.info("стоп рендера %s: отмена", job_id[:8])
            self._cancel_requested = True
            if self._active_runner:
                self._active_runner.kill()
        else:
            self.db.update_job(job_id, status=JobStatus.CANCELED.value)
            self._emit_job(job_id)

    def retry_job(self, job_id) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return
        # ERROR без анализа (нет scenes_json) — на повторный анализ; кадры
        # сохранены, диапазон/сцена уже известны — просто снова в очередь
        if job["status"] == JobStatus.ERROR.value and not job["scenes_json"]:
            self.db.update_job(job_id, status=JobStatus.ANALYZING.value, error=None)
            self._emit_job(job_id)
            threading.Thread(target=self._analyze_job, args=(job_id,),
                             daemon=True).start()
            return
        # FAILED — не терминальный статус: повтор возвращает такие кадры в работу
        # (реплика важна: без неё воркеры продолжат считать кадр занятым)
        for f in self.db.frames(job_id):
            if f["status"] != FrameStatus.FAILED.value:
                continue
            fields = {"status": FrameStatus.PENDING.value, "output_file": None,
                      "node_id": None, "delivered": 0}
            self.db.update_frame(job_id, f["frame"], **fields)
            self.bus.emit({"type": "frame_repl", "job_id": job_id,
                           "frame": f["frame"], "fields": fields})
        # свои DONE-кадры без файла; чужие не трогаем — они могут быть в пути
        self._heal_missing_local_frames(job_id)
        self.db.update_job(job_id, status=JobStatus.QUEUED.value, error=None)
        self._emit_job(job_id)

    def delete_job(self, job_id) -> None:
        if job_id == self._active_job_id:
            log.info("стоп рендера %s: удаление", job_id[:8])
            self._cancel_requested = True
            if self._active_runner:
                self._active_runner.kill()
        self.db.tombstone(job_id)
        self._clear_previews(job_id)
        self._clear_packed(job_id)
        self._clear_work(job_id)
        self._clear_log(job_id)
        self.bus.emit({"type": "job_deleted", "job_id": job_id})

    def hide_job(self, job_id) -> None:
        """Локальное скрытие чужой DONE (спека 2026-07-26): данные и кадры
        живы, репликация продолжается; job_hidden — ЛОКАЛЬНОЕ событие для
        UI, net-сервис его игнорирует (в отличие от job_deleted, который
        уходит в сеть tombstone'ом)."""
        self.db.set_hidden_at(job_id, time.time())
        self.bus.emit({"type": "job_hidden", "job_id": job_id})

    def edit_job(self, job_id, fields: dict) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return
        reset = any(k in fields and fields[k] != job[k]
                    for k in ("scene", "frame_start", "frame_end"))
        if ("scene" in fields and fields["scene"] != job["scene"]
                and job["scenes_json"]):
            sc = next((s for s in json.loads(job["scenes_json"])
                       if s["name"] == fields["scene"]), None)
            if sc is not None:
                # B24: file_format/engine следуют за сценой (от file_format
                # зависят имена плейсхолдеров _ph_path — то есть весь дележ
                # кадров), а сценовые варнинги пересчитываются — иначе
                # переключение на сцену с File Output оставляло задачу сетевой
                # с валидным манифестом, и файлы нод терялись молча
                fields = dict(fields,
                              file_format=sc.get("file_format") or job["file_format"],
                              engine=sc.get("engine") or job["engine"],
                              warnings_json=self._scene_warnings_json(job, sc))
        if "extra_args" in fields:
            # варнинг аргументов пересчитывается СИММЕТРИЧНО: появляется при
            # установке, исчезает при очистке. Манифест при этом не трогаем —
            # в отличие от пути File Output, очистка аргументов возвращает
            # задачу в сеть без повторного анализа
            base = fields.get("warnings_json", job["warnings_json"])
            current = json.loads(base) if base else []
            current = [w for w in current if w != self._EXTRA_ARGS_WARNING]
            if (fields["extra_args"] or "").strip():
                current.append(self._EXTRA_ARGS_WARNING)
            fields = dict(fields,
                          warnings_json=(json.dumps(current, ensure_ascii=False)
                                         if current else None))
        if "output_override" in fields or "scene" in fields:
            # B6: пересчёт раскрытого пути при правке шаблона ИЛИ смене сцены
            # (шаблон может содержать {scene}) — раскрытие только у владельца,
            # воркер получит output_resolved уже готовым репликацией.
            # view_layer/camera сюда не входят: PATCH их не редактирует
            # (спека, PatchIn их не принимает) — их пересчитает create_variants.
            merged = {**job, **fields}
            tpl = merged.get("output_override")
            fields = dict(fields, output_resolved=(
                tokens.resolve(tpl, merged) if tokens.has_tokens(tpl) else None))
        self.db.update_job(job_id, **fields)
        if reset:
            j = self.db.get_job(job_id)
            self.db.replace_frames(job_id, j["frame_start"], j["frame_end"])
            self.db.update_job(job_id, status=JobStatus.QUEUED.value, error=None)
            self._clear_previews(job_id)
        self._emit_job(job_id)

    def _scene_warnings_json(self, job: dict, sc: dict) -> str | None:
        """Варнинги после смены сцены — БЕЗ повторного probe (B24): повторный
        анализ нельзя — _analyze_job_slotted выбирает сцену по active_scene
        файла и затёр бы то самое переключение, ради которого запущен.
        Сценовые варнинги (_SCENE_WARNINGS) выводимы локально из
        scenes_json; файловые (пути/чтение) от сцены не зависят — переносим
        как есть. Порядок как в анализе: файловые, затем сценовые."""
        old = json.loads(job["warnings_json"]) if job["warnings_json"] else []
        # _SCENE_WARNINGS, а НЕ _UNFIXABLE_WARNINGS: варнинг доп. аргументов
        # не выводится из сцены и ниже не переподнимается — снять его здесь
        # значило бы молча вернуть задачу в сеть с локальными аргументами
        warnings = [w for w in old if w not in self._SCENE_WARNINGS]
        if sc.get("file_outputs"):
            warnings.append(self._FILE_OUTPUT_WARNING)
        if not sc.get("composite_linked", True):
            warnings.append(self._COMPOSITE_UNLINKED_WARNING)
        return json.dumps(warnings, ensure_ascii=False) if warnings else None

    def _variant_warnings_json(self, job: dict, sc: dict) -> str | None:
        """Варнинги клона: сценовые под ВЫБРАННУЮ сцену (_scene_warnings_json,
        как в edit_job) + варнинг доп. аргументов, пересчитанный симметрично
        edit_job'овской ветке "extra_args" — но от значения исходной задачи
        (клон его просто наследует, не редактирует)."""
        base = self._scene_warnings_json(job, sc)
        current = json.loads(base) if base else []
        current = [w for w in current if w != self._EXTRA_ARGS_WARNING]
        if (job.get("extra_args") or "").strip():
            current.append(self._EXTRA_ARGS_WARNING)
        return json.dumps(current, ensure_ascii=False) if current else None

    def create_variants(self, job_id: str, selections: list[dict],
                        collections: list[dict] | None = None) -> dict:
        """B5: конструктор клонов (спека 2026-07-24-job-window-stage-b,
        раздел "Создание клонов"). Каждая селекция (scene, view_layer, camera)
        без совпадения среди живых участников связки становится новой
        задачей-клоном; исходная задача не трогается (кроме bundle_id).
        Гейты и валидация — здесь, а не в api.py: create_variants перемешивает
        доступ к scenes_json/варнингам/токенам, которые и так живут в этом
        классе, и роуту не нужно знать их форму (тот же приём, что и PeerError
        для адресных команд пирам)."""
        job = self.db.get_job(job_id)
        if not job:
            raise VariantError(404, "Задача не найдена")
        if job["owner_id"] not in (None, self.node_id):
            raise VariantError(403, "Задачу может править только её владелец")
        if job["status"] == JobStatus.ANALYZING.value:
            raise VariantError(409, "Задача анализируется")
        if not selections:
            raise VariantError(400, "Список вариантов пуст")
        scenes = json.loads(job["scenes_json"]) if job["scenes_json"] else []
        by_name = {s["name"]: s for s in scenes}
        for sel in selections:
            sc = by_name.get(sel["scene"])
            if sc is None:
                raise VariantError(400, "Сцена не найдена в файле: " + sel["scene"])
            if "view_layers" not in sc:
                # легаси-анализ (до probe v2): у сцены нет данных о слоях/
                # камерах вовсе — сверять селекцию не с чем, а принудительный
                # re-analyze здесь недопустим (урок B24: затёр бы выбор сцены)
                raise VariantError(
                    409, "Данные о слоях и камерах появятся после повторного "
                    "анализа")
            if sel["view_layer"] not in {vl["name"] for vl in sc["view_layers"]}:
                raise VariantError(
                    400, "Слой не найден в сцене: " + sel["view_layer"])
            if sel["camera"] not in (sc.get("cameras") or []):
                raise VariantError(
                    400, "Камера не найдена в сцене: " + sel["camera"])

        # bundle_id назначается ДО диффа (а не после, как в прозе спеки) —
        # иначе на первом вызове job["bundle_id"] был бы None, и сравнение
        # "j['bundle_id'] == job['bundle_id']" ложно поймало бы ЛЮБУЮ другую
        # ещё не связанную задачу (у неё bundle_id тоже NULL). Результат
        # эквивалентен, но без этой ловушки.
        if not job.get("bundle_id"):
            self.db.update_job(job_id, bundle_id=uuid.uuid4().hex)
            job = self.db.get_job(job_id)
        bundle_id = job["bundle_id"]

        all_jobs = self.db.list_jobs()  # уже отсортированы по sort_order, created_at
        bundle_members = [job] + [j for j in all_jobs
                                  if j["id"] != job_id and j["bundle_id"] == bundle_id]
        existing_keys = {(m["scene"], m.get("view_layer"), m.get("camera"))
                         for m in bundle_members}

        collections_json = (json.dumps(collections, ensure_ascii=False)
                            if collections is not None else None)

        to_create = []
        skipped = 0
        for sel in selections:
            key = (sel["scene"], sel["view_layer"], sel["camera"])
            if key in existing_keys:
                skipped += 1
                continue
            existing_keys.add(key)  # дубль внутри одного запроса тоже не плодим
            to_create.append(sel)

        created_ids = []
        if to_create:
            # sort_order: смежно после исходной/последнего живого участника
            # связки и ДО следующей СТОРОННЕЙ задачи — дробные значения между
            # соседями, тот же принцип, что у frontend'ового sortOrderBetween
            # (SortableJobList/format.ts), просто на N элементов сразу
            anchor = max(m["sort_order"] for m in bundle_members)
            member_ids = {m["id"] for m in bundle_members}
            nxt = next((j for j in all_jobs
                       if j["sort_order"] > anchor and j["id"] not in member_ids),
                      None)
            n = len(to_create)
            if nxt is not None:
                step = (nxt["sort_order"] - anchor) / (n + 1)
                sort_values = [anchor + step * (i + 1) for i in range(n)]
            else:
                sort_values = [anchor + (i + 1) for i in range(n)]

            for sel, sort_value in zip(to_create, sort_values):
                sc = by_name[sel["scene"]]
                # enabled=0 на вставке (B5-фикс, ревью): между этим INSERT и
                # финальным update_job ниже run_loop (тик 0.05с, отдельный
                # поток из threadpool FastAPI — общего лока на всю операцию
                # нет) мог бы схватить строку как обычную свою QUEUED-задачу
                # и отрендерить её БЕЗ view_layer/camera. enabled=1 ставится
                # ТОЛЬКО вместе с остальными полями, одной атомарной записью.
                new_job = self.db.create_job(
                    job["blend_path"], sel["scene"], sc["frame_start"], sc["frame_end"],
                    blender_id=job["blender_id"], output_override=job["output_override"],
                    enabled=0)
                new_id = new_job["id"]
                file_format = sc.get("file_format") or job["file_format"]
                engine = sc.get("engine") or job["engine"]
                # B6: output_resolved от полей КЛОНА (его view_layer/camera/
                # scene), не исходной — иначе все клоны раскрыли бы один и тот
                # же путь
                clone_row = {**job, "scene": sel["scene"],
                            "view_layer": sel["view_layer"], "camera": sel["camera"],
                            "engine": engine}
                tpl = job.get("output_override")
                output_resolved = (tokens.resolve(tpl, clone_row)
                                   if tokens.has_tokens(tpl) else None)
                self.db.update_job(
                    new_id,
                    sort_order=sort_value,
                    scenes_json=job["scenes_json"],
                    file_format=file_format,
                    engine=engine,
                    manifest_json=job["manifest_json"],
                    warnings_json=self._variant_warnings_json(job, sc),
                    packed_blend_path=job["packed_blend_path"],
                    extra_args=job["extra_args"],
                    view_layer=sel["view_layer"],
                    camera=sel["camera"],
                    collections_json=collections_json,
                    bundle_id=bundle_id,
                    output_resolved=output_resolved,
                    approved=job["approved"],
                    owner_id=self.node_id,
                    enabled=1)  # закрывает окно гонки, открытое create_job(enabled=0)
                created_ids.append(new_id)

        for new_id in created_ids:
            self._emit_job(new_id)
        self._emit_job(job_id)
        return {"created": [self.job_out(i) for i in created_ids],
                "skipped": skipped}

    def _clear_previews(self, job_id) -> None:
        try:
            for pattern in (f"{job_id}_*.png", f"{job_id}_*.jpg"):
                for p in (self.data_dir / "previews").glob(pattern):
                    p.unlink()
        except OSError:
            pass

    def _clear_packed(self, job_id) -> None:
        try:
            packed = self.data_dir / "packed" / f"{job_id}.blend"
            packed.unlink(missing_ok=True)
            packed.with_name(packed.name + ".tmp").unlink(missing_ok=True)
        except OSError:
            pass

    def _clear_log(self, job_id) -> None:
        """Лог задачи и его ротированный архив: в отличие от превью, packed-копии
        и рабочей папки, они не удалялись при удалении задачи никогда."""
        try:
            for suffix in (".log", ".log.1"):
                (self.data_dir / "logs" / f"{job_id}{suffix}").unlink(missing_ok=True)
        except OSError:
            pass

    def _clear_work(self, job_id) -> None:
        """Рабочая папка чужой задачи (скачанный blend + ассеты + вывод) — она
        весит столько же, сколько исходный проект, и раньше не удалялась НИКОГДА:
        ни при завершении, ни при удалении задачи, ни на старте."""
        try:
            shutil.rmtree(self.data_dir / "work" / str(job_id), ignore_errors=True)
        except OSError:
            pass

    def effective_output(self, job_row: dict) -> str | None:
        """B6: эффективный шаблон вывода — раскрытый (output_resolved), если
        он есть, иначе сырой output_override как есть (шаблон без токенов,
        либо строка ещё не проанализирована/это чужая задача — воркер сам
        ничего не раскрывает, output_resolved приезжает репликацией готовым).
        Единая точка для всех потребителей (argv рендера, плейсхолдеры,
        preflight-проверка папки, доставка кадров владельцу, роут /paths) —
        без неё каждое место рисковало бы читать сырой шаблон с литеральными
        {токенами}."""
        return job_row.get("output_resolved") or job_row.get("output_override")

    def job_out(self, job_id) -> dict | None:
        job = self.db.get_job(job_id)
        if not job:
            return None
        counts = self.db.frame_counts(job_id)
        job.update(frames_total=counts["total"], frames_done=counts["done"],
                   frames_failed=counts["failed"],
                   current_frame=self._current_frame if job_id == self._active_job_id else None,
                   local_phase=(self._phase if job_id == self._active_job_id
                                else self._analysis_phase.get(job_id)))
        job["scenes"] = json.loads(job["scenes_json"]) if job["scenes_json"] else []
        job.pop("scenes_json", None)
        job["warnings"] = json.loads(job["warnings_json"]) if job["warnings_json"] else []
        job["force_network"] = bool(job.get("force_network"))
        job.pop("manifest_json", None)
        job.pop("priority", None)
        job["avg_frame_seconds"] = self.db.avg_frame_seconds(job_id)
        job["render_started_at"] = self.db.render_started_at(job_id)
        last = self.db.last_done_frame(job_id)
        job["last_output_file"] = last["output_file"] if last else None
        outgoing = (
            self.delivery.pending_count(job_id)
            if getattr(self, "delivery", None) else 0)
        job["frames_awaiting_delivery"] = (
            max(outgoing, counts["awaiting_delivery"])
            if job["owner_id"] in (None, self.node_id) else outgoing)
        out = self.effective_output(job)  # B6: раскрытый путь, а не сырой шаблон
        if not out:
            sc = next((s for s in job["scenes"] if s["name"] == job["scene"]), None)
            out = sc["output_path"] if sc else None
        job["output_path"] = out
        return job

    def stop(self) -> None:
        self._stopped = True
        self._running = False
        if self._active_runner:
            self._pause_requested = True
            self._active_runner.kill()

    # --- планировщик ---

    async def run_loop(self) -> None:
        while not self._stopped:
            # свип — ДО выбора задачи, а не только в холостой ветке: пока очередь
            # не пуста, _next_job всегда что-то возвращает, и самолечение
            # доставки (_maintain_own_render + grace) на загруженном узле не
            # выполнялось вовсе. Внутри свип троттлится 2 секундами.
            self._sweep_owner_completions()
            job = self._next_job() if self._running else None
            if job is None:
                self.keep_awake(False)  # простой — сну не мешаем (no-op, если уже снято)
                await asyncio.sleep(0.05)
                continue
            job_id = job["id"]
            foreign = job["owner_id"] not in (None, self.node_id)
            # B1: с этого места и до конца задачи машина не должна уснуть —
            # подготовка чужой задачи (скачивания) и рендер. Между задачами
            # подряд запрет не снимается (снимет холостая ветка выше).
            self.keep_awake(True)
            prepared = None
            if foreign:
                # планировщик выбрал чужую задачу — готовим её локально (Blender,
                # файлы, рабочая папка). Отказ → локальный пропуск на окно, БЕЗ
                # ERROR в реплике (у других узлов может получиться).
                prepared = await self._prepare_foreign(job)
                if prepared is None:
                    continue
                if self._stopped or not self._running:
                    # очередь остановили, пока шла подготовка (скачивания — секунды):
                    # НЕ запускаем полный рендер на остановленной очереди
                    continue
            try:
                await self._run_job(job, prepared=prepared)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                for f in self.db.frames(job_id):
                    if f["status"] == FrameStatus.RENDERING.value:
                        self.db.update_frame(job_id, f["frame"],
                                             status=FrameStatus.PENDING.value)
                if foreign:
                    # воркер не переводит чужую задачу в ERROR — просто
                    # откладывает её у себя
                    self._skip_until[job_id] = time.time() + self._foreign_skip_s
                else:
                    self.db.update_job(job_id, status=JobStatus.ERROR.value, error=str(e))
                self._active_runner = None
                self._active_job_id = None
                self._current_frame = None
                self._phase = None
                self._emit_job(job_id)
        self.keep_awake(False)

    async def _prepare_foreign(self, job: dict) -> tuple[Path, Path] | None:
        """Готовит чужую задачу к рендеру в отдельном потоке (скачивания —
        блокирующие). Прогресс фаз идёт в панель текущего рендера через
        job_out.local_phase. Отказ → _skip_until на окно и None (run_loop
        просто перейдёт к следующей задаче), без правки статуса в реплике."""
        job_id = job["id"]
        self._active_job_id = job_id
        self._phase = "Подготовка задачи…"
        self._emit_job(job_id)

        def progress(msg: str) -> None:
            log.debug("подготовка %s: %s", job_id[:8], msg)
            self._phase = msg
            self._emit_job(job_id)

        try:
            exe, second = await asyncio.to_thread(
                prepare_remote_job, job, cache=self.cache,
                peers=self.peers_provider(), blenders_dir=self.blenders_dir,
                work_root=self.data_dir / "work", progress=progress,
                # без верхней границы зависшая подготовка держала run_loop, и
                # узел переставал рендерить в том числе СВОИ задачи
                deadline=time.monotonic() + self._prepare_timeout_s,
                should_abort=lambda: (self._stopped or not self._running
                                      or not self.peer_allowed(job["owner_id"])),
                ensure_blender=self.ensure_blender)
        except Exception as e:  # непредвиденный сбой подготовки — тоже пропуск
            exe, second = None, str(e)

        self._phase = None
        if exe is None:
            log.info("подготовка чужой задачи %s не удалась: %s", job_id[:8], second)
            self._skip_until[job_id] = time.time() + self._foreign_skip_s
            self.bus.emit({"type": "prepare_failed", "job_id": job_id,
                          "reason": second})
            self._active_job_id = None
            self._emit_job(job_id)
            return None
        # убрать «Подготовка…» из UI даже если статус не сменится (на мульти-
        # воркерном пути задача уже RENDERING, и _run_job не эмитит смену статуса)
        self._emit_job(job_id)
        return exe, second  # (blender_exe, work_dir)

    def _job_is_networked(self, job_id) -> bool:
        """Задача участвует в межузловой репликации — либо ею владеет другой
        узел, либо в сети виден хотя бы один живой пир (спека этапа 2 §4):
        в обоих случаях наш прогресс по кадрам нужен клеймами остальным
        узлам, иначе они рискуют задублировать наш рендер."""
        job = self.db.get_job(job_id)
        if job is None:
            return False
        if job["owner_id"] not in (None, self.node_id):
            return True
        now = time.time()
        window = self.claims.ttl_s if self.claims else 60
        return any(p["last_seen"] > now - window for p in self.db.peers())

    def _next_job(self) -> dict | None:
        # единый порядок по sort_order среди ВСЕХ кандидатов (свои и чужие
        # вперемешку) — свои задачи не имеют приоритета просто за то, что
        # они свои; дележ работы внутри задачи разруливают клеймы (Task 3)
        now = time.time()
        for job in self.db.list_jobs():
            status = job["status"]
            if status not in (JobStatus.QUEUED.value, JobStatus.RENDERING.value):
                continue
            if not job["enabled"]:
                continue  # снята галка «выполнять» — не рендерим нигде
            if job["owner_id"] in (None, self.node_id):
                if status == JobStatus.QUEUED.value:
                    return job
                continue  # RENDERING своя — это мы её и рендерим прямо сейчас
            # чужая задача — только за закрытыми гейтами (спека §4)
            job_id = job["id"]
            reason = self._foreign_gate_reason(job, now)
            if reason is not None:
                self._debug_gate(job_id, reason)
                continue
            self._debug_gate(job_id, None)
            return job
        return None

    def _foreign_gate_reason(self, job: dict, now: float) -> str | None:
        """Почему чужую задачу сейчас нельзя взять (None — можно). Порядок
        гейтов прежний (спека §4); вынесено ради debug-лога причин."""
        job_id = job["id"]
        if now < self._skip_until.get(job_id, 0):
            return "локальный пропуск после отказа подготовки"
        if not self.online():
            return "узел в локальном режиме"
        if not self.peer_allowed(job["owner_id"]):
            return "владелец задачи несовместим или код фермы не совпадает"
        if not self.network_allowed(job):
            return "варнинги задачи (без force_network)"
        if not job["manifest_json"]:
            return "нет манифеста"
        if not self.blender_available(job["blender_id"]):
            return f"нет Blender {job['blender_id']}"
        if not self._has_free_frame(job_id):
            return "нет свободных кадров"
        return None

    def _debug_gate(self, job_id: str, reason: str | None) -> None:
        # _next_job крутится 20 раз/с — пишем только ПЕРЕМЕНУ причины
        prev = self._gate_reasons.get(job_id)
        if prev == reason:
            return
        self._gate_reasons[job_id] = reason
        if reason is None:
            log.debug("чужая задача %s: гейты открыты, берём", job_id[:8])
        else:
            log.debug("чужая задача %s пропущена: %s", job_id[:8], reason)

    def _has_free_frame(self, job_id) -> bool:
        """Есть ли у задачи PENDING-кадр вне живых чужих клеймов — без этого
        подбирать чужую задачу нет смысла: либо всё сделано, либо всё уже
        забрали другие воркеры (несколько воркеров одной задачи — штатно).
        Считаем по ДИАПАЗОНУ задачи: у воркера строк кадров ещё может не быть
        (чужая задача приходит по репликации без них — их заведёт _run_job),
        поэтому отсутствующий кадр диапазона трактуем как PENDING (свободный)."""
        job = self.db.get_job(job_id)
        if job is None:
            return False
        claimed = self.claims.claimed_frames(job_id) if self.claims else set()
        frames = {f["frame"]: f["status"] for f in self.db.frames(job_id)}
        for fr in range(job["frame_start"], job["frame_end"] + 1):
            status = frames.get(fr, FrameStatus.PENDING.value)
            if status == FrameStatus.PENDING.value and fr not in claimed:
                return True
        return False

    def _unfinished_frames_under_live_claims(self, job_id) -> bool:
        """Оставшиеся PENDING/RENDERING заняты живыми чужими воркерами.

        Возраст клейма не ограничивает длительность кадра: живость узла
        определяет ClaimsRuntime по анонсам, а не по скорости рендера.
        """
        if self.claims is None:
            return False
        pending = [f["frame"] for f in self.db.frames(job_id)
                   if f["status"] in (FrameStatus.PENDING.value, FrameStatus.RENDERING.value)]
        if not pending:
            return False
        claimed = self.claims.claimed_frames(job_id)
        return all(fr in claimed for fr in pending)

    def _sweep_owner_completions(self) -> None:
        """Фоновое обслуживание своих задач (зовётся из run_loop перед выбором
        задачи, троттлится 2 с),
        застрявших в RENDERING: воркеры могли исчезнуть, оставив дыры или
        DONE-кадры без доставки, а наш проход уже кончился. Троттлим, чтобы не
        сканировать кадры на каждой итерации цикла."""
        now = time.time()
        if now - self._last_completion_sweep < 2.0:
            return
        self._last_completion_sweep = now
        for job in self.db.list_jobs():
            if (job["owner_id"] in (None, self.node_id)
                    and job["status"] == JobStatus.RENDERING.value
                    and job["id"] != self._active_job_id):  # активную не трогаем
                self._maintain_own_render(job["id"])
            elif (job["owner_id"] in (None, self.node_id)
                  and job["status"] == JobStatus.ERROR.value
                  and job["error"] == INCOMPLETE_PASS_ERROR):
                # Исправление старого ложного ERROR допустимо только с полным
                # набором реальных результатов; реальные сбои не возобновляем.
                self.owner_completion_check(job["id"])

    def _release_unclaimed_rendering_frames(self, job_id) -> None:
        # После потери воркера его RENDERING не должен ждать бесконечно.
        # Проверка клейма и сброс сериализованы с сетевым DONE/новым клеймом.
        with self.db._lock:
            claimed = self.claims.claimed_frames(job_id) if self.claims else set()
            for f in self.db.frames(job_id):
                if f["status"] == FrameStatus.RENDERING.value and f["frame"] not in claimed:
                    fields = {"status": FrameStatus.PENDING.value, "node_id": None,
                              "started_at": None, "finished_at": None, "output_file": None,
                              "delivered": 0, "generation": f["generation"]}
                    self.db.update_frame(job_id, f["frame"], **fields)
                    self.bus.emit({"type": "frame_repl", "job_id": job_id,
                                   "frame": f["frame"], "fields": fields})

    def _maintain_own_render(self, job_id) -> None:
        """Своя RENDERING-задача, чей проход уже кончился: разгребаем последствия
        смерти воркеров и добиваем задачу.
        1) DONE-кадр удалённого воркера без файла → откат в PENDING, если узел
           МЁРТВ ИЛИ файл не приехал дольше delivery_grace_s (воркер жив, но
           перезапустился и потерял очередь доставки — она живёт в памяти) (свип клеймов такой кадр не тронет — он уже
           не PENDING). 2) появились свободные дыры (PENDING вне живых клеймов) →
           задача обратно в QUEUED, чтобы _next_job перевыбрал её и владелец
           добрал дыры (свою RENDERING планировщик пропускает). 3) дыр нет →
           закрыть, если все кадры реально DONE с файлами."""
        with self._completion_lock, self.db._lock:
            job = self.db.get_job(job_id)
            if (job is None or job["owner_id"] not in (None, self.node_id)
                    or job["status"] != JobStatus.RENDERING.value
                    or job_id == self._active_job_id):
                return  # отмена/доставка могли опередить фоновый свип
            recovered = self._record_existing_frames(job_id, publish=True)
            self._release_unclaimed_rendering_frames(job_id)
            ttl = self.claims.ttl_s if self.claims else 60
            live = {p["node_id"] for p in self.peers_provider()
                    if p["last_seen"] > time.time() - ttl}
            for f in self.db.frames(job_id):
                key = (job_id, f["frame"])
                if not self._awaits_frame_delivery(f):
                    self._awaiting_delivery.pop(key, None)
                    continue
                first_seen = self._awaiting_delivery.setdefault(key, time.time())
                # узел мёртв — ждать нечего; узел жив, но доставки нет дольше grace
                # (например, воркер перезапустился и потерял очередь) — тоже откат
                if (f["node_id"] in live
                        and time.time() - first_seen < self._delivery_grace_s):
                    continue
                self._awaiting_delivery.pop(key, None)
                fields = {"status": FrameStatus.PENDING.value, "delivered": 0,
                         "output_file": None, "node_id": None}
                if self.db.reset_frame_if_done(job_id, f["frame"], **fields):
                    self.bus.emit({"type": "frame_repl", "job_id": job_id,
                                  "frame": f["frame"], "fields": fields})
            if self._has_free_frame(job_id):
                self.db.update_job(job_id, status=JobStatus.QUEUED.value)
                self._emit_job(job_id)
                return
            self.owner_completion_check(job_id)
            if recovered and self.db.get_job(job_id)["status"] == JobStatus.RENDERING.value:
                self._emit_job(job_id)

    def _awaits_frame_delivery(self, frame: dict) -> bool:
        from .net.delivery import frame_file_stat

        return (frame["status"] == FrameStatus.DONE.value
                and frame["node_id"] not in (None, self.node_id)
                and (not frame["delivered"] or not frame["output_file"]
                     or frame_file_stat(Path(frame["output_file"])) is None))

    def _heal_missing_local_frames(self, job_id) -> bool:
        """Свои (локально отрендеренные) DONE-кадры, чьего файла нет на диске —
        реальная потеря (гонка застолбление/запись, либо файл кто-то стёр):
        условный откат в PENDING (только если кадр всё ещё DONE — не затираем
        параллельную доставку) и задача обратно в QUEUED, чтобы владелец
        перерендерил дыру (иначе _next_job пропустил бы её как свою RENDERING).
        Кадры удалённых воркеров (node_id чужой) без файла НЕ трогаем — их файл
        ещё в доставке (DeliveryQueue шлёт с задержкой), это не наша потеря.
        Возвращает True, если что-то откатили."""
        healed = False
        for f in self.db.frames(job_id):
            if f["status"] != FrameStatus.DONE.value:
                continue
            output_file = f["output_file"]
            if output_file and Path(output_file).exists():
                continue
            if output_file and not Path(output_file).parent.exists():
                # нет всей папки вывода — это сбой диска/сети, а не потеря кадра:
                # сброс здесь означал бы полный перерендер задачи на ровном месте
                continue
            if f["node_id"] not in (None, self.node_id):
                continue  # удалённый кадр — файл в пути, ждём доставки
            fields = {"status": FrameStatus.PENDING.value, "delivered": 0,
                     "output_file": None, "node_id": None}
            if self.db.reset_frame_if_done(job_id, f["frame"], **fields):
                self.bus.emit({"type": "frame_repl", "job_id": job_id,
                              "frame": f["frame"], "fields": fields})
                healed = True
        if healed:
            self.db.update_job(job_id, status=JobStatus.QUEUED.value)
            self._emit_job(job_id)
        return healed

    def owner_completion_check(self, job_id, note: str | None = None) -> None:
        """Вызывается при каждом принятом кадре (owner_receive_frame), в конце
        своего RENDERING-прохода (_run_job) и фоновым свипом run_loop:
        закрывает СВОЮ задачу, когда все кадры реально DONE — воркеры могут
        доделывать кадры уже после того, как наш собственный проход закончился.
        Задачу закрывает только владелец. Самолечение и ожидание доставки — в
        _heal_missing_local_frames и проверке ниже. Тело под _completion_lock:
        проверка «все DONE» и закрытие должны быть атомарны относительно других
        конкурентных вызовов, иначе один поток закроет задачу DONE, пока другой
        откатил свою дыру в PENDING (тихая потеря кадра)."""
        with self._completion_lock, self.db._lock:
            job = self.db.get_job(job_id)
            if job is None:
                return
            if job["owner_id"] not in (None, self.node_id):
                return  # чужую задачу закрывает её владелец, не мы
            legacy_incomplete = (job["status"] == JobStatus.ERROR.value
                                 and job["error"] == INCOMPLETE_PASS_ERROR)
            if (job["status"] not in (JobStatus.QUEUED.value, JobStatus.RENDERING.value)
                    and not legacy_incomplete):
                return
            frames = self.db.frames(job_id)
            if not frames or any(f["status"] != FrameStatus.DONE.value for f in frames):
                return
            if legacy_incomplete:
                try:
                    if any(not f["output_file"] or not Path(f["output_file"]).is_file()
                           or Path(f["output_file"]).stat().st_size == 0 for f in frames):
                        return  # старый ERROR без полного вывода не перезапускаем
                except OSError:
                    return  # диск мог пропасть между is_file и stat; очередь живёт
            # свои дыры без файла — сброс+перерендер; задача ушла в QUEUED, не закрываем
            if self._heal_missing_local_frames(job_id):
                return
            # свой DONE-кадр, чья папка вывода целиком недоступна (диск/сеть
            # отвалились) — _heal_missing_local_frames намеренно НЕ откатывает
            # его в PENDING (файл физически цел, просто сейчас не виден; откат
            # означал бы перерендер задачи на ровном месте), но закрывать
            # задачу DONE без единого доступного файла нельзя — это ровно то,
            # против чего существует этот гейт. Ранний выход: статус не
            # меняем, задачу держим в RENDERING и её закроет фоновый
            # свип, когда шара вернётся.
            if self._output_unreachable(job_id, frames):
                return
            # DONE-кадры удалённых воркеров, чей файл ещё не долетел — ждём
            # доставки, задачу не закрываем (закроется, когда файлы приедут)
            if any(self._awaits_frame_delivery(f) for f in frames):
                return
            self.db.update_job(job_id, status=JobStatus.DONE.value, error=note)
            self._emit_job(job_id)

    def _output_unreachable(self, job_id, frames) -> bool:
        """Недоступен каталог вывода целиком (отвалилась сетевая шара), а не
        пропал отдельный кадр. Тот же критерий, что и в guard'е
        _heal_missing_local_frames — держим их согласованными в одном месте."""
        for f in frames:
            if f["status"] != FrameStatus.DONE.value:
                continue
            if f["node_id"] not in (None, self.node_id):
                continue  # чужой кадр до доставки указывает на путь воркера
            out = f["output_file"]
            if out and not Path(out).exists() and not Path(out).parent.exists():
                return True
        return False

    def _settle_own_job(self, job_id, *, code=0, last_error=None,
                        note: str | None = None) -> None:
        """Единственная точка, где СВОЯ задача получает терминальный статус после
        прохода. Раньше закрытие шло двумя обходными путями (ранний выход
        _run_job и ветка code==0 в finally); оба не смотрели ни на FAILED-кадры,
        ни на наличие файлов — задача с дырой объявлялась выполненной."""
        # Доставка последнего кадра не может закрыть DONE между чтением
        # кадров и записью нашего промежуточного статуса. Порядок локов общий.
        with self._completion_lock, self.db._lock:
            self.owner_completion_check(job_id, note=note)
            job = self.db.get_job(job_id)
            if (job is None or job["owner_id"] not in (None, self.node_id)
                    or job["status"] not in (JobStatus.QUEUED.value, JobStatus.RENDERING.value)):
                return
            if code == 0 and not last_error:
                self._release_unclaimed_rendering_frames(job_id)
            frames = self.db.frames(job_id)
            failed = sorted(f["frame"] for f in frames
                            if f["status"] == FrameStatus.FAILED.value)
            if code != 0 or last_error:
                # реальный сбой Blender: в QUEUED не возвращаем — планировщик тут же
                # подхватил бы задачу и уронил её снова. ERROR тут предохранитель.
                msg = last_error or (
                    f"Рендер прерван — процесс Blender завершился аварийно "
                    f"(код {code}). Готовые кадры сохранены — рендер продолжится "
                    f"при следующем включении рендера.")
                self.db.update_job(job_id, status=JobStatus.ERROR.value, error=msg)
            elif failed:
                self.db.update_job(
                    job_id, status=JobStatus.ERROR.value,
                    error=(f"Не отрендерены кадры: {format_frame_ranges(failed)}. "
                           "Нажмите «Повторить», чтобы попробовать снова."))
            elif self._has_free_frame(job_id):
                self.db.update_job(job_id, status=JobStatus.QUEUED.value)
            elif (self._unfinished_frames_under_live_claims(job_id)
                  or any(self._awaits_frame_delivery(f) for f in frames)):
                # Ждём чужой работы: кадры дорабатывают живые воркеры либо готовый
                # кадр ещё в доставке. RENDERING выставляем ЯВНО, а не «оставляем»:
                # на пути РАННЕГО ВЫХОДА _run_job задача ещё QUEUED (RENDERING
                # проставляется ниже по коду), и без этого _next_job выбирал бы её
                # снова немедленно. Ранний выход не содержит ни одного await, так
                # что это не busy-loop, а полная остановка event loop вместе с API,
                # WebSocket и UI. Задачу закроет owner_completion_check по доставке
                # либо вернёт в работу _maintain_own_render по истечении grace.
                self.db.update_job(job_id, status=JobStatus.RENDERING.value)
            elif self._output_unreachable(job_id, frames):
                # каталог вывода недоступен целиком (отвалилась сетевая шара):
                # кадры на месте, судить о готовности нельзя. Держим RENDERING —
                # тогда обещание «закроет фоновый свип» становится правдой
                self.db.update_job(job_id, status=JobStatus.RENDERING.value)
            else:
                self.db.update_job(
                    job_id, status=JobStatus.ERROR.value,
                    error=INCOMPLETE_PASS_ERROR)
            self._emit_job(job_id)

    def _maybe_preempt(self, job_id) -> None:
        if self._pause_requested or self._cancel_requested or not self._running:
            return
        active = self.db.get_job(job_id)
        if active and active["owner_id"] not in (None, self.node_id) and not self.peer_allowed(active["owner_id"]):
            self._preempt_requested = True
            if self._active_runner:
                self._active_runner.kill()
            return
        nxt = self._next_job()
        # вытесняем только СВОЕЙ более приоритетной задачей: чужую задачу
        # run_loop всё равно не запустит (Task 5), а прервать ради неё свой
        # рендер — впустую потерять прогресс
        if (active and nxt and nxt["owner_id"] in (None, self.node_id)
                and nxt["sort_order"] < active["sort_order"]):
            log.info("стоп рендера %s: вытесняет %s", job_id[:8], nxt["id"][:8])
            self._preempt_requested = True
            if self._active_runner:
                self._active_runner.kill()

    def _preflight_output_dir(self, job: dict) -> str | None:
        """Проверка папки вывода до запуска Blender; текст ошибки или None."""
        out_tpl = self.effective_output(job)  # B6: раскрытый путь, не сырой шаблон
        if not out_tpl and job["scenes_json"]:
            sc = next((s for s in json.loads(job["scenes_json"])
                       if s["name"] == job["scene"]), None)
            out_tpl = sc["output_path"] if sc else None
        out_dir = output_dir_for(job["blend_path"], out_tpl)
        if out_dir is None:
            return None
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return (f"Папка вывода недоступна: {out_dir} ({e}). Проверьте путь "
                    "вывода в файле или переопределите его в настройках задачи.")
        return None

    async def _run_job(self, job: dict, prepared: tuple[Path, Path] | None = None) -> None:
        job_id = job["id"]
        foreign = job["owner_id"] not in (None, self.node_id)
        if not foreign:
            self._record_existing_frames(job_id, publish=True)
        log.info("старт рендера %s (%s, %s)", job_id[:8],
                 "чужая" if foreign else "своя", job.get("blend_path"))
        self._active_job_id = job_id
        self._pause_requested = False
        self._cancel_requested = False
        self._preempt_requested = False
        self._current_frame = None
        last_error = None
        rendered = 0
        skipped = 0

        if foreign:
            # чужая задача приходит по репликации БЕЗ строк кадров (job_update их
            # не создаёт — только frame_update). Заводим недостающие кадры из
            # диапазона задачи как PENDING (не трогая уже реплицированные — их
            # статусы важны для дележа) ДО проверки first_pending_frame ниже,
            # иначе воркер счёл бы задачу пустой и сразу вышел.
            existing = {f["frame"] for f in self.db.frames(job_id)}
            for fr in range(job["frame_start"], job["frame_end"] + 1):
                if fr not in existing:
                    self.db.update_frame(job_id, fr, status=FrameStatus.PENDING.value)

        start = self.db.first_pending_frame(job_id)
        if start is None:
            # чужую задачу без незанятых кадров воркер НЕ закрывает (её закрывает
            # владелец) — просто нечего делать. Закрывать свою имеет право только
            # owner_completion_check: у задачи могут быть FAILED-кадры или
            # DONE-кадры без файла
            if not foreign:
                self._settle_own_job(job_id)
            self._active_job_id = None
            return

        if foreign:
            # рендер чужой задачи по слепку манифеста в подготовленной папке:
            # blend = work_dir/<relpath blend (manifest[0])>, вывод — в work_dir/out
            exe = str(prepared[0])
            work_dir = prepared[1]
            manifest = json.loads(job["manifest_json"] or "[]")
            if not manifest:
                # не должно случаться (prepare_remote_job отказал бы без манифеста),
                # но не падаем IndexError, если задача проскочила гейты
                self._active_job_id = None
                return
            blend_path = str(work_dir / manifest[0]["relpath"])
            output_override = str(work_dir / "out" / "frame_####")
            # статус в реплике: QUEUED → RENDERING (rev-конфликт безопасен); если
            # уже RENDERING (другой воркер/владелец) — не трогаем
            cur = self.db.get_job(job_id)
            if cur and cur["status"] == JobStatus.QUEUED.value:
                self.db.update_job(job_id, status=JobStatus.RENDERING.value)
                self._emit_job(job_id)
        else:
            preflight_error = self._preflight_output_dir(job)
            if preflight_error:
                self.db.update_job(job_id, status=JobStatus.ERROR.value,
                                   error=preflight_error)
                self._emit_job(job_id)
                self._active_job_id = None
                return
            exe = self.resolve_blender(job["blender_id"])
            blend_path = job["blend_path"]
            # B6: раскрытый путь (output_resolved), а не сырой шаблон с
            # токенами — эта же переменная ниже идёт и в build_args (-o), и
            # в ph_tpl для _ph_path/плейсхолдеров (skip-existing)
            output_override = self.effective_output(job)
            self.db.update_job(job_id, status=JobStatus.RENDERING.value)
            self._emit_job(job_id)

        # --- сетевой рендер: клеймы + цифровые плейсхолдеры + доставка кадров ---
        from .net.delivery import frame_file_stat, frame_filename
        networked = self.claims is not None and self._job_is_networked(job_id)
        # ЭФФЕКТИВНЫЙ шаблон вывода: у владельца без output_override Blender пишет
        # по output_path сцены — плейсхолдеры должны лечь ровно туда, иначе
        # skip-existing не сработает и владелец пере-рендерит чужие клеймы
        ph_tpl = output_override
        if not ph_tpl and job["scenes_json"]:
            sc = next((s for s in json.loads(job["scenes_json"])
                       if s["name"] == job["scene"]), None)
            ph_tpl = sc["output_path"] if sc else None
        out_dir_r = output_dir_for(blend_path, ph_tpl) if ph_tpl else None
        # Task 8: composite_linked=False — весь реальный вывод сцены идёт
        # нодами File Output, а по render.filepath use_placeholder кладёт
        # только пустышки; пропуск «уже готовых» кадров по ним опасен, так
        # что для этой сцены skip-existing отключаем целиком. Отсутствие поля
        # (старый кэш scenes_json/старый probe) трактуем как «подключён» —
        # никакого поведенческого дрейфа для обычных сцен.
        composite_linked = True
        if job["scenes_json"]:
            scc = next((s for s in json.loads(job["scenes_json"])
                       if s["name"] == job["scene"]), None)
            if scc is not None:
                composite_linked = scc.get("composite_linked", True)
        file_format = job["file_format"]
        owner_peer = (next((p for p in self.peers_provider()
                            if p["node_id"] == job["owner_id"]), None) if foreign else None)
        placeholdered: set[int] = set()
        placeholder_lock = threading.RLock()
        started_frames: set[int] = set()
        render_generations: dict[int, int] = {}
        reschedule = False
        # кадры, для которых кадр УЖЕ ЗАКРЫТ (DONE выставлен в _close_frame) —
        # основным путём или фолбэком (см. ниже). Не путать с "видели Saved:":
        # видеть — не значит закрывать сразу, см. pending_saved.
        closed_frames: set[int] = set()
        # не-основной Saved: (файл прохода ноды File Output композитора) для
        # ТЕКУЩЕГО незакрытого кадра — кандидат на закрытие ФОЛБЭКОМ, если
        # основной Saved: для этого кадра так и не придёт. НИКАКИХ побочных
        # эффектов в момент появления кандидата: реально наблюдаемый порядок
        # (эксперимент, task-4-report.md) — проход печатается РАНЬШЕ основного
        # кадра, и немедленное закрытие кадра проходом отправило бы файл
        # прохода в доставку владельцу первым, портя итоговый кадр.
        pending_saved: dict[int, str] = {}

        def _ph_path(frame: int) -> Path:
            return out_dir_r / frame_filename(ph_tpl, frame, file_format)

        def write_placeholder(frame: int) -> None:
            # 0-байтовый файл на месте кадра: Blender (use_overwrite=False) его
            # пропустит. Существующий реальный кадр не трогаем.
            if out_dir_r is None:
                return
            p = _ph_path(frame)
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                with placeholder_lock:
                    with p.open("xb"):
                        pass
                    placeholdered.add(frame)
            except FileExistsError:
                pass  # доставка или Blender уже создали файл — не обнулять
            except OSError:
                pass

        def remove_placeholder(frame: int) -> None:
            # снимаем ТОЛЬКО свой плейсхолдер (0 байт), не реальный кадр
            if out_dir_r is not None:
                p = _ph_path(frame)
                try:
                    with self.db._lock, placeholder_lock:
                        if p.exists() and p.stat().st_size == 0:
                            p.unlink()
                except OSError:
                    pass
            with placeholder_lock:
                placeholdered.discard(frame)

        def _close_frame(frame: int, path: str) -> None:
            # единственная точка реального закрытия кадра (DONE + rendered +
            # доставка) — вызывается ровно один раз на кадр, независимо от
            # числа нод File Output: либо сразу основным Saved:, либо
            # фолбэком из pending_saved (см. on_event/после run() ниже).
            nonlocal rendered
            generation = render_generations.get(frame, 0)
            current = self.db.get_frame(job_id, frame)
            if networked and (current is None or current["generation"] != generation):
                return  # результат прохода до owner-reset уже не актуален
            if networked and current["status"] == FrameStatus.DONE.value:
                return  # другой узел/владелец уже закрыл этот кадр
            fields = {"status": FrameStatus.DONE.value,
                     "output_file": path, "finished_at": time.time(),
                     "generation": generation, "node_id": self.node_id,
                     "delivered": int(not foreign)}
            if networked:
                if not self.db.mark_frame_done_if_not(
                        job_id, frame, expected_generation=generation, **fields):
                    return
            else:
                self.db.update_frame(job_id, frame, **fields)
            closed_frames.add(frame)
            pending_saved.pop(frame, None)
            rendered += 1
            self.bus.emit({"type": "frame_repl", "job_id": job_id, "frame": frame,
                          "fields": {**fields, "node_id": self.node_id}})
            self._emit_job(job_id)
            if foreign and owner_peer is not None and getattr(self, "delivery", None):
                # доставляем готовый кадр владельцу (add будит фоновый поток
                # доставки); реплика DONE ушла выше — владелец примет файл,
                # даже если она обогнала доставку (owner_receive_frame)
                self.delivery.add(job_id, frame, path, owner_peer, generation=generation)
            self._maybe_preempt(job_id)

        def on_event(event: dict) -> None:
            nonlocal last_error, rendered, skipped, reschedule
            if reschedule:
                return  # дочитать буфер убитого устаревшего прохода без мутаций
            if event["type"] == "frame":
                # Fra:N приходит в каждой строке лога — реагируем только на
                # смену кадра, иначе started_at затирается повторами
                if event["frame"] != self._current_frame:
                    prev = self._current_frame
                    if prev is not None and prev not in closed_frames and prev in pending_saved:
                        # основной Saved: для прошлого кадра так и не пришёл до
                        # смены кадра — закрываем его фолбэком (файлом прохода)
                        _close_frame(prev, pending_saved[prev])
                    self._current_frame = event["frame"]
                    fields = {"status": FrameStatus.RENDERING.value,
                             "started_at": time.time(),
                             "generation": render_generations.get(event["frame"], 0)}
                    if networked:
                        if not self.db.start_frame_if_not_done(
                                job_id, event["frame"], **fields):
                            reschedule = True
                            log.info("кадр %s/%s уже готов или сброшен; пересчёт прохода",
                                     job_id[:8], event["frame"])
                            if self._active_runner:
                                self._active_runner.kill()
                            return
                        self.claims.local_claim(job_id, event["frame"])
                    else:
                        self.db.update_frame(job_id, event["frame"], **fields)
                    started_frames.add(event["frame"])
                    self.bus.emit({"type": "frame_repl", "job_id": job_id,
                                  "frame": event["frame"], "fields": fields})
                    self._emit_job(job_id)
            elif event["type"] == "saved":
                frame = self._current_frame
                if frame is None:
                    # кадр неизвестен — сопоставить с DB-строкой кадра нечем;
                    # закрыть/отложить некуда, старое поведение — только счётчик
                    rendered += 1
                    return
                if frame in closed_frames:
                    return  # кадр уже закрыт (основным путём или фолбэком) — игнорируем
                # сцена может писать файлы нодами File Output композитора — они
                # тоже печатают "Saved:". Основной кадр отличаем по ОЖИДАЕМОМУ
                # ИМЕНИ ФАЙЛА (не по каталогу — нода File Output может писать
                # в тот же каталог, что и основной вывод, под другим именем).
                # Каталог вывода задачи может быть не определён (пустой
                # output_path сцены без output_override — у чужих задач
                # output_override навязан, так что сюда попадают только
                # свои) — тогда сравнивать не с чем, и is_main НЕ должен
                # становиться True по умолчанию: раньше (до этого фикса)
                # именно так первый же Saved: немедленно закрывал кадр и
                # блокировал все следующие барьером closed_frames, включая
                # основной, если он придёт вторым (регрессия относительно
                # базы, где побеждала последняя безусловная перезапись).
                # Вместо этого путь уходит в тот же pending_saved-кандидат,
                # что и не-основной путь ниже: каждый следующий Saved:
                # перезаписывает предыдущего кандидата, и флаш на смене
                # кадра/конце прохода закрывает кадр ПОСЛЕДНИМ пришедшим —
                # как и раньше, до всей этой ветки.
                is_main = False
                if out_dir_r is not None:
                    try:
                        is_main = (Path(event["path"]).resolve()
                                   == _ph_path(frame).resolve())
                    except (OSError, ValueError):
                        is_main = False
                if not is_main:
                    # не основной путь — только запоминаем кандидата фолбэка,
                    # БЕЗ побочных эффектов (ни DONE, ни rendered, ни доставки):
                    # реально наблюдаемый порядок — проход раньше основного
                    # (task-4-report.md); закрывать кадр немедленно значило бы
                    # отдать файл прохода в доставку владельцу первым и
                    # необратимо испортить итоговый кадр (delivery.add ставит
                    # его первым в очередь; дубль-шорткат у владельца не даст
                    # прийти следом настоящему кадру).
                    pending_saved[frame] = event["path"]
                    # вытеснение не должно ждать закрытия кадра: закрытие
                    # этого кандидата отложено (флаш на смене кадра/конце
                    # прохода), но более приоритетная своя задача обязана
                    # вытеснить текущую сразу же, как только кадр реально
                    # сохранён на диск — иначе (при отсутствии дальнейших
                    # событий, напр. раннер сразу встал в ожидание kill())
                    # вытеснение никогда не произойдёт: _close_frame (и его
                    # вызов _maybe_preempt) наступит только ПОСЛЕ того, как
                    # раннер будет убит, а убивает его именно _maybe_preempt —
                    # замкнутый круг без этого вызова здесь.
                    self._maybe_preempt(job_id)
                    return
                _close_frame(frame, event["path"])
            elif event["type"] == "skipped":
                # Blender пропустил кадр (файл на месте). Засчитываем DONE ТОЛЬКО
                # для РЕАЛЬНОГО файла (>0 байт) — 0-байтовый файл это наш
                # плейсхолдер (кадр делает другой узел ИЛИ устаревший плейсхолдер
                # брошенного клейма): пометить его DONE значило бы закрыть кадр
                # пустым файлом (тихая потеря). Ключ — размер файла, не набор
                # placeholdered (он живёт лишь один _run_job, файлы — дольше).
                frame = event.get("frame")
                path = event.get("path")
                if frame is not None and path:
                    row = self.db.get_frame(job_id, frame)
                    if row and row["status"] == FrameStatus.DONE.value:
                        return
                    if frame_file_stat(Path(path), verify_png=file_format == "PNG") is None:
                        return
                    skipped += 1
                    if foreign:
                        _close_frame(frame, path)
                        return
                    fields = {"status": FrameStatus.DONE.value, "output_file": path,
                              "generation": row["generation"] if row else 0,
                              "delivered": 1}
                    self.db.update_frame(job_id, frame, **fields)
                    self.bus.emit({"type": "frame_repl", "job_id": job_id,
                                  "frame": frame, "fields": fields})
                    self._emit_job(job_id)
            elif event["type"] == "progress":
                # Blender 5.0.0 не пишет «Fra:» в строке прогресса — кадр берём
                # текущий (из маркера RMAN_FRAME); нет и его — прогресс без
                # кадра фронту бесполезен, пропускаем
                frame = event["frame"] if event["frame"] is not None else self._current_frame
                if frame is None:
                    return
                self.bus.emit({"type": "progress", "job_id": job_id,
                               "frame": frame, "sample": event["sample"],
                               "total": event["total"],
                               "remaining_s": event.get("remaining_s"),
                               "mem": event.get("mem")})
            elif event["type"] == "error":
                last_error = event["message"]

        log_path = self.data_dir / "logs" / f"{job_id}.log"
        code = None
        try:
            if networked:
                self.claims.register_render(job_id, write_placeholder,
                                            lambda: self._current_frame, remove_placeholder)
            attempts = 0
            while not self._stopped:
                # дыра = PENDING-кадр вне живых чужих клеймов — то, что должны
                # отрендерить именно мы (клеймы других узлов Blender пропустит)
                claimed = self.claims.claimed_frames(job_id) if networked else set()
                frame_rows = self.db.frames(job_id)
                holes = sorted(f["frame"] for f in frame_rows
                               if f["status"] == FrameStatus.PENDING.value
                               and f["frame"] not in claimed)
                if not holes:
                    code = 0  # рендерить нечего: всё готово или занято живыми чужими клеймами
                    break
                attempts += 1
                if attempts > MAX_RENDER_PASSES:
                    if foreign:
                        self._skip_until[job_id] = time.time() + self._foreign_skip_s
                    elif not last_error:
                        # своя задача: дыра не закрывается MAX_RENDER_PASSES попыток
                        # подряд (code==0, но кадр не сдвигается). Без явного
                        # last_error _settle_own_job увидел бы свободный кадр и тут
                        # же вернул бы задачу в QUEUED — планировщик тут же забрал
                        # бы её снова и уткнулся в ту же дыру (тесная петля
                        # перезапуска Blender). last_error переводит решение в
                        # первую (ERROR) ветку _settle_own_job.
                        last_error = (
                            f"Кадр не удаётся отрендерить за {MAX_RENDER_PASSES} "
                            "попыток подряд — рендер прерван, чтобы не крутиться "
                            "в цикле. Нажмите «Повторить», проверив файл или "
                            "настройки сцены.")
                    break
                reschedule = False
                closed_frames.clear()
                pending_saved.clear()
                started_frames.clear()
                render_generations = {f["frame"]: f["generation"] for f in frame_rows}
                # Устаревший 0-байтовый огрызок на месте дыры снимаем ВСЕГДА, а не
                # только в сети: его создаёт сам Blender (use_placeholder=True) в
                # начале каждого кадра, и после убийства процесса он остаётся на
                # диске. Тогда skip-existing пропускает кадр при КАЖДОМ следующем
                # запуске, и кадр не отрендерится уже никогда. remove_placeholder
                # удаляет только файлы нулевого размера — реальный кадр не тронет.
                for fr in holes:
                    if foreign and networked and out_dir_r is not None:
                        # После owner-reset старый реальный файл воркера тоже
                        # устарел. Иначе skip-existing выдаст его за результат
                        # нового поколения, не поставив заново в доставку.
                        # Ограничиваем удаление временным выводом этой задачи;
                        # исходные кадры владельца здесь никогда не трогаем.
                        with self.db._lock:
                            fresh = self.db.get_frame(job_id, fr)
                            if (fresh and fresh["status"] == FrameStatus.PENDING.value
                                    and fresh["generation"] > 0
                                    and fresh["generation"] == render_generations[fr]
                                    and fresh["output_file"] is None
                                    and fr not in self.claims.claimed_frames(job_id)):
                                p = _ph_path(fr)
                                try:
                                    if p.resolve().parent == (work_dir / "out").resolve():
                                        p.unlink(missing_ok=True)
                                except OSError:
                                    pass
                    remove_placeholder(fr)
                if networked:
                    # плейсхолдеры ставим на всё, что НЕ рендерим (DONE и живые
                    # чужие клеймы), чтобы отрендерить только дыры
                    for f in self.db.frames(job_id):
                        if f["frame"] in claimed or f["status"] == FrameStatus.DONE.value:
                            write_placeholder(f["frame"])
                self._current_frame = None
                # превью силами Blender (Task 6) нужно ТОЛЬКО для EXR — PIL не
                # умеет его читать. Для PNG/JPEG/TIFF/TGA/BMP файл на диске уже
                # display-referred, и наложение view transform поверх уже
                # применённого испортило бы картинку (плоский повторный
                # тон-мэппинг); эти форматы api.py и так превьюит через PIL.
                exr_output = ext_for_format(file_format) == ".exr"
                # Task 3: вариантный пре-скрипт (слой/камера/коллекции клона)
                # идёт ПЕРВЫМ — настройка сцены должна случиться до
                # skip-existing/превью, а не после. Для задач без вариантных
                # полей build_variant_pre возвращает "" и argv не меняется
                # вовсе (регрессия по образцу этапа A).
                variant_pre = variant_script.build_variant_pre(
                    job["view_layer"], job["camera"], job["collections_json"])
                pre_script = (
                    (variant_pre + "\n" if variant_pre else "")
                    + render_script.build_pre_script(
                        skip_existing=composite_linked,
                        preview_dir=str(self.data_dir / "previews") if exr_output else None,
                        job_id=job_id if exr_output else None))
                # B7: аргументы применяются ТОЛЬКО к своей задаче — у чужой
                # поле локальное и потому пустое (в _JOB_COLS его нет).
                # Битую строку из БД глотаем: рендер без аргументов лучше
                # падения задачи, которую пользователь уже поставил в очередь
                try:
                    from .cli_args import parse_and_validate
                    extra = parse_and_validate(job["extra_args"])
                except Exception:
                    log.warning(f"bad extra_args: job_id={job_id}")
                    extra = []
                from . import config, render_device
                device_script = render_device.build_script(
                    config.load_settings().get("render_device"))
                argv = build_args(exe, blend_path, job["scene"], holes[0], holes[-1],
                                  output_override, pre_script=pre_script,
                                  extra_args=extra, device_script=device_script)
                runner = self.runner_factory(argv, log_path)
                self._active_runner = runner
                try:
                    code = await runner.run(on_event)
                except asyncio.CancelledError:
                    # трактуем отмену корутины как паузу: сохраняем кадр
                    self._pause_requested = True
                    runner.kill()
                    raise
                # проход завершился — ПОСЛЕДНИЙ кадр прохода не получает
                # события смены кадра (следующего "Fra:" уже не будет), поэтому
                # его кандидат-фолбэк (не основной Saved:, если основной так и
                # не пришёл) применяем здесь явно
                last_frame = self._current_frame
                # диагностика (2026-09-21, HEMATOGEN: проходы обрывались без
                # «Blender quit») — чем кончился проход и кто его прервал
                log.info("проход рендера %s завершён: code=%s pause=%s cancel=%s "
                         "preempt=%s кадр=%s", job_id[:8], code,
                         self._pause_requested, self._cancel_requested,
                         self._preempt_requested, last_frame)
                if (last_frame is not None and last_frame not in closed_frames
                        and last_frame in pending_saved):
                    _close_frame(last_frame, pending_saved[last_frame])
                if reschedule:
                    # Изменение готовности между постановкой заглушек и
                    # render_pre: пересобрать диапазон, не выдавая kill за ERROR.
                    code = 0
                    continue
                if (self._pause_requested or self._cancel_requested
                        or self._preempt_requested or code != 0):
                    break  # прерывание/ошибка — финализация в finally
        finally:
            if networked:
                self.claims.unregister_render()
                # убираем свои 0-байтовые плейсхолдеры: реальные кадры придут
                # доставкой (перезапишет), а брошенный 0-байтовый файл иначе
                # позже был бы принят Blender'ом за готовый кадр (skip-existing)
                with placeholder_lock:
                    cleanup_frames = list(placeholdered)
                for fr in cleanup_frames:
                    remove_placeholder(fr)
            # незавершённый кадр не должен остаться в RENDERING
            stuck = FrameStatus.PENDING.value
            if not (self._pause_requested or self._cancel_requested
                    or self._preempt_requested) and code != 0:
                stuck = FrameStatus.FAILED.value
            for f in self.db.frames(job_id):
                if f["status"] != FrameStatus.RENDERING.value:
                    continue
                if networked and (f["frame"] not in started_frames or
                                  f["generation"] != render_generations.get(f["frame"])):
                    continue  # завершение нашего прохода не освобождает чужие кадры
                if foreign:
                    # чужую задачу воркер НЕ метит FAILED и НЕ реплицирует: кадр
                    # обратно в PENDING локально, без frame_repl. Терминальным
                    # статусом кадра владеет владелец; чужой клейм истечёт по TTL
                    # (Task 3) и кадр вернётся в работу. FAILED от воркера навсегда
                    # заклинил бы кадр у владельца (first_pending_frame его минует).
                    self.db.update_frame(job_id, f["frame"],
                                         status=FrameStatus.PENDING.value)
                else:
                    fields = {"status": stuck}
                    self.db.update_frame(job_id, f["frame"], **fields)
                    self.bus.emit({"type": "frame_repl", "job_id": job_id,
                                  "frame": f["frame"], "fields": fields})

            # активные поля обнуляем ДО статусных апдейтов и _emit_job ниже:
            # job_out подмешивает current_frame/local_phase, пока _active_job_id
            # совпадает, и финальный job_update иначе уносит устаревший кадр —
            # фронт держит такую задачу в «Сейчас рендерится» до следующего эмита
            self._active_runner = None
            self._active_job_id = None
            self._current_frame = None
            self._phase = None

            # СТАТУС задачи в finally меняет только владелец своей задачи. Воркер
            # чужой задачи никогда не переводит её в DONE/ERROR/…/CANCELED — задачу
            # закрывает её владелец (её кадры доставляются в Task 6). Локально
            # оставляем как есть (обычно RENDERING).
            if not foreign:
                if self._cancel_requested:
                    self.db.update_job(job_id, status=JobStatus.CANCELED.value)
                    self._emit_job(job_id)
                elif self._pause_requested or self._preempt_requested:
                    self.db.update_job(job_id, status=JobStatus.QUEUED.value)
                    self._emit_job(job_id)
                else:
                    if skipped and not rendered:
                        note = (f"Рендер не выполнялся — все кадры ({skipped}) уже "
                                "были в папке вывода (перезапись выключена).")
                    elif skipped:
                        note = (f"Отрендерено кадров: {rendered}, пропущено уже "
                                f"существующих: {skipped}.")
                    else:
                        note = None
                    self._settle_own_job(job_id, code=code,
                                         last_error=last_error, note=note)
            else:
                # чужой рендер: статус задачи не трогаем (её закрывает владелец)
                if code != 0 and not (self._pause_requested or self._cancel_requested
                                      or self._preempt_requested):
                    # упал — откладываем задачу у себя на окно, чтобы не долбить
                    # её в цикле без бэкоффа (симметрично пути с исключением)
                    self._skip_until[job_id] = time.time() + self._foreign_skip_s
                self._emit_job(job_id)  # обновить local_phase/current_frame в UI

    def _emit_job(self, job_id) -> None:
        out = self.job_out(job_id)
        # скрытую карточку в UI не возвращаем — иначе эхо входящего upsert'а
        # от _echo_to_ui вернёт её обратно (спека 2026-07-26)
        if out and out.get("hidden_at") is None:
            self.bus.emit({"type": "job_update", "job": out})
