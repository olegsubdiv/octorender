"""Доставка готовых кадров владельцу задачи (спека этапа 2C §7).

`frame_filename` — имя файла кадра по шаблону вывода Blender.
`owner_receive_frame` — приёмник кадра на стороне владельца (вызывается
API-роутом `POST /api/net/frame/{job_id}/{frame}`).
`DeliveryQueue` — очередь недоставленного на стороне воркера: файл кадра
остаётся в его рабочей папке, пока владелец не подтвердит приём; ретраи
переживают временную недоступность владельца (офлайн/перезапуск сети).
"""

import hashlib
import json
import math
import re
import stat
import tempfile
import threading
import time
from pathlib import Path

import httpx
from PIL import Image

from ..applog import log
from .security import FarmAuth
from ..models import FrameStatus
from ..queue_manager import output_dir_for
from ..renderer import ext_for_format


def frame_filename(output_path: str | None, frame: int, file_format: str | None) -> str:
    """Имя файла (без папки — она берётся отдельно через `output_dir_for`)
    по шаблону вывода Blender: последовательность `#` заменяется номером
    кадра, дополненным нулями до её длины; шаблон без `#` получает номер
    суффиксом к имени; каталог-шаблон (кончается разделителем) или None —
    просто номер с нулями. Расширение по формату добавляется, если в
    шаблоне его ещё нет.

    Несколько раздельных серий `#` в шаблоне (например, `a_##_b_####`) —
    как в самом Blender, номером кадра заменяется только ПОСЛЕДНЯЯ серия;
    остальные остаются в имени буквально."""
    ext = ext_for_format(file_format)
    if not output_path or output_path.endswith(("/", "\\")):
        return f"{frame:04d}{ext}"
    name = Path(output_path).name
    has_ext = bool(Path(name).suffix)
    matches = list(re.finditer(r"#+", name))
    if matches:
        m = matches[-1]
        padded = str(frame).zfill(len(m.group()))
        name = name[:m.start()] + padded + name[m.end():]
    else:
        name = f"{name}{frame:04d}"
    if not has_ext:
        name += ext
    return name


def _job_output_template(job: dict, override: str | None) -> str | None:
    """`override` — уже эффективный (раскрытый B6, если были токены) шаблон,
    вычисленный вызывающей стороной через QueueManager.effective_output;
    здесь только фолбэк на output_path сцены, если он пуст."""
    out_tpl = override
    if not out_tpl and job.get("scenes_json"):
        scenes = json.loads(job["scenes_json"])
        sc = next((s for s in scenes if s["name"] == job.get("scene")), None)
        out_tpl = sc["output_path"] if sc else None
    return out_tpl


def owner_output_location(qm, job: dict) -> tuple[str | None, Path]:
    template = _job_output_template(job, qm.effective_output(job))
    directory = output_dir_for(job["blend_path"], template)
    return template, directory if directory is not None else qm.data_dir / "received" / job["id"]


def frame_file_stat(path: Path, *, verify_png: bool = False):
    """Проверить готовый файл, не принимая заглушки и незаконченные PNG."""
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
            return None
        if verify_png:
            with path.open("rb") as stream:
                stream.seek(-12, 2)
                if stream.read() != b"\x00\x00\x00\x00IEND\xaeB`\x82":
                    return None
                stream.seek(0)
                with Image.open(stream, formats=["PNG"]) as image:
                    image.verify()
        return info
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
        return None


def owner_receive_frame(qm, job_id: str, frame: int, sha256: str, node_id: str,
                        data: bytes, generation: int = 0, *,
                        render_started_at: float | None = None,
                        render_finished_at: float | None = None) -> dict:
    """Владелец принимает кадр, доставленный воркером.

    Задача должна существовать и принадлежать этому узлу — иначе
    `ValueError` (api.py транслирует его в 404, если задачи нет, или 409,
    если узел не владелец). Кадр, уже отмеченный DONE (второй воркер успел
    раньше или доставка задвоилась), подтверждается без перезаписи файла.
    Проверка поколения, запись файла и фиксация DONE сериализованы с
    owner-reset тем же DB-локом. Устаревший результат подтверждается без
    записи; более новое поколение воркера не меняет состояние владельца.
    Сетевые события и проверка завершения идут ПОСЛЕ освобождения DB-лока:
    owner_completion_check сам берёт completion-lock перед DB-локом.
    """
    with qm.db._lock:
        result, fields = _owner_receive_locked(qm, job_id, frame, sha256, node_id,
                                                data, generation, render_started_at, render_finished_at)
    if fields is not None:
        qm.bus.emit({"type": "frame_repl", "job_id": job_id, "frame": frame,
                     "fields": fields})
        qm._emit_job(job_id)
    if result.get("ok") and not result.get("stale"):
        qm.owner_completion_check(job_id)
    return result


def _owner_receive_locked(qm, job_id, frame, sha256, node_id, data, generation,
                          render_started_at=None, render_finished_at=None):
    job = qm.db.get_job(job_id)
    if job is None:
        raise ValueError(f"unknown job {job_id}")
    if job["owner_id"] not in (None, qm.node_id):
        raise ValueError(f"node {qm.node_id} does not own job {job_id}")

    existing = qm.db.get_frame(job_id, frame)
    current_generation = existing["generation"] if existing else 0
    if generation < current_generation:
        return {"ok": True, "stale": True, "duplicate": True}, None
    if generation > current_generation:
        return {"ok": False, "error": "Поколение кадра ещё не известно владельцу"}, None

    # B6: владелец кладёт доставленный кадр по СВОЕМУ эффективному
    # (раскрытому) шаблону — воркер рендерил чужую задачу по локальному
    # временному пути и о токенах ничего не знает
    out_tpl, out_dir = owner_output_location(qm, job)
    dest = out_dir / frame_filename(out_tpl, frame, job.get("file_format"))

    # Дубль только если файл уже
    # РЕАЛЬНО на диске владельца (>0 байт). Кадр может быть DONE в реплике
    # (frame_repl обогнал доставку — репликация мгновенна, pump раз в ~5с), но
    # файла ещё нет — тогда доставку принимаем и файл пишем (перенос из ревью
    # Task 4/2: иначе DONE-кадр без файла заклинивал бы owner_completion_check).
    if existing and existing["status"] == FrameStatus.DONE.value:
        acknowledged = (existing["delivered"] and existing["output_file"]
                        and Path(existing["output_file"]) == dest)
        if frame_file_stat(dest, verify_png=not acknowledged and job["file_format"] == "PNG"):
            result = {"ok": True, "duplicate": True}
            if not job["enabled"]:
                result["job_disabled"] = True
            fields = None
            if not acknowledged:
                # Реплика воркера могла опередить POST. Файл уже лежит у
                # владельца: подтверждаем его в БД, сохраняя автора и время.
                fields = {**existing, "output_file": str(dest), "delivered": 1}
                qm.db.update_frame(job_id, frame, output_file=str(dest), delivered=1)
            return result, fields

    if hashlib.sha256(data).hexdigest() != sha256:
        return {"ok": False, "error": "Хэш полученного кадра не совпадает"}, None

    # Доставка может идти часами: её время не является окончанием рендера.
    def sane_stamp(value):
        return (isinstance(value, (int, float)) and math.isfinite(value)
                and 0 < value <= time.time() + 300)
    started = render_started_at if sane_stamp(render_started_at) else None
    finished = render_finished_at if sane_stamp(render_finished_at) else None
    if started and finished and started > finished:
        started = finished = None
    if existing and existing["generation"] == generation:
        # PENDING после reset сохраняет старые времена: они относятся к
        # прошлому поколению и не годятся даже при совпадении generation строки.
        if existing["status"] == FrameStatus.DONE.value and existing.get("node_id") in (None, node_id):
            started = started or (existing.get("started_at") if sane_stamp(existing.get("started_at")) else None)
            finished = finished or (existing.get("finished_at") if sane_stamp(existing.get("finished_at")) else None)
        elif existing["status"] == FrameStatus.RENDERING.value and existing.get("node_id") == node_id:
            started = started or (existing.get("started_at") if sane_stamp(existing.get("started_at")) else None)
    if started and finished and started > finished:
        started = None
    fields = {"status": FrameStatus.DONE.value, "output_file": str(dest),
             "node_id": node_id, "delivered": 1, "started_at": started, "finished_at": finished,
             "generation": generation}

    # Замена готовым файлом не оставляет нулевое окно для удаления заглушек.
    temporary = None
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=out_dir, prefix=f".{dest.name}.",
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(dest)
    except OSError as e:
        return {"ok": False, "error": f"Не удалось записать файл кадра: {e}"}, None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    qm.db.update_frame(job_id, frame, **fields)
    result = {"ok": True}
    if not job["enabled"]:
        result["job_disabled"] = True  # воркеру: прекрати слать/рендерить
    return result, fields


class DeliveryQueue:
    """Очередь недоставленных кадров на воркере."""

    def __init__(self, db, data_dir, node_id: str, http=None, on_drop=None, resolve_peer=lambda p: p):
        self.db = db
        self.data_dir = Path(data_dir)
        self.node_id = node_id
        self.http = http
        self.on_drop = on_drop
        self.resolve_peer = resolve_peer
        self._entries: list[dict] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._wake = threading.Event()  # add()/stop() будят фоновый цикл

    def add(self, job_id: str, frame: int, path: Path, owner: dict,
            generation: int | None = None) -> None:
        if generation is None:
            row = self.db.get_frame(job_id, frame) if self.db is not None else None
            generation = row["generation"] if row else 0
        with self._lock:
            self._entries.append({"job_id": job_id, "frame": frame,
                                  "path": Path(path), "owner": owner,
                                  "generation": generation})
        self._wake.set()  # доставить сразу, не дожидаясь интервала фонового цикла

    def pending_count(self, job_id: str | None = None) -> int:
        with self._lock:
            if job_id is None:
                return len(self._entries)
            return sum(1 for e in self._entries if e["job_id"] == job_id)

    def rescan(self, entries: list[dict]) -> None:
        """Восстанавливает недоставленные записи после рестарта процесса
        (сканирование work/*/out — забота вызывающего кода, здесь только
        принимается уже собранный список)."""
        with self._lock:
            for e in entries:
                row = (self.db.get_frame(e["job_id"], e["frame"])
                       if self.db is not None else None)
                self._entries.append({"job_id": e["job_id"], "frame": e["frame"],
                                      "path": Path(e["path"]), "owner": e["owner"],
                                      "generation": e.get("generation",
                                                          row["generation"] if row else 0)})

    def _post(self, url: str, data: bytes):
        if self.http is not None:
            return self.http.post(url, content=data, timeout=30)
        with httpx.Client(timeout=30, auth=FarmAuth()) as client:
            return client.post(url, content=data, timeout=30)

    def _deliver(self, entry: dict) -> str:
        """'ok' — доставлено; 'retry' — попробовать позже; 'drop' — задачи у
        владельца больше нет (404); 'ok_drop' — кадр принят, но задача
        выключена (job_disabled) — в обоих случаях снять все записи задачи."""
        path: Path = entry["path"]
        try:
            data = path.read_bytes()
        except OSError:
            return "retry"
        sha256 = hashlib.sha256(data).hexdigest()
        owner = self.resolve_peer(entry["owner"])
        if owner is None:
            return "retry"
        url = (f"http://{owner['address']}:{owner['api_port']}/api/net/frame/"
               f"{entry['job_id']}/{entry['frame']}?sha256={sha256}"
               f"&node_id={self.node_id}&generation={entry.get('generation', 0)}")
        row = self.db.get_frame(entry["job_id"], entry["frame"]) if self.db is not None else None
        if row and row["generation"] == entry.get("generation", 0):
            for key in ("started_at", "finished_at"):
                if row.get(key) is not None:
                    url += f"&render_{key}={row[key]}"
        try:
            resp = self._post(url, data)
            if resp.status_code == 404:
                return "drop"   # задачи у владельца нет — снять записи
            if resp.status_code != 200:
                return "retry"
            body = resp.json()
            if body.get("job_disabled"):
                result = "ok_drop"  # кадр принят, но задача выключена — снять записи
            else:
                result = "ok" if body.get("ok") else "retry"
        except Exception:
            return "retry"
        # Task 7: миниатюра — best-effort довесок к уже доставленному кадру,
        # отправляется ПОСЛЕ того, как исход доставки кадра уже определён и
        # вне try/except выше, так что физически не может превратить успешную
        # доставку кадра в retry — `_deliver_thumb` сама всё глотает.
        if result in ("ok", "ok_drop") and not body.get("stale"):
            self._deliver_thumb(entry)
        return result

    def _deliver_thumb(self, entry: dict) -> None:
        """Довозит владельцу миниатюру кадра (Task 6 пишет её на диск
        воркера в `previews/{job_id}_{frame}.jpg` в момент рендера) —
        строго best-effort: нет файла, сеть недоступна, ответ не 200 —
        молча пропускаем. Кадр уже доставлен, это лишь удобство превью."""
        try:
            thumb = self.data_dir / "previews" / f"{entry['job_id']}_{entry['frame']}.jpg"
            if not thumb.exists():
                return
            data = thumb.read_bytes()
            owner = self.resolve_peer(entry["owner"])
            if owner is None:
                return
            url = (f"http://{owner['address']}:{owner['api_port']}/api/net/thumb/"
                   f"{entry['job_id']}/{entry['frame']}")
            self._post(url, data)
        except Exception:
            pass

    def _remove_delivered(self, entry: dict) -> None:
        with self._lock:
            if entry in self._entries:
                self._entries.remove(entry)
        # Начало нового поколения тоже берёт DB-лок: между проверкой и
        # удалением старого файла оно не должно успеть записать новый результат.
        with self.db._lock if self.db is not None else threading.RLock():
            row = (self.db.get_frame(entry["job_id"], entry["frame"])
                   if self.db is not None else None)
            if row and row["generation"] != entry.get("generation", 0):
                return  # старый ответ не удаляет результат уже нового прохода
            try:
                entry["path"].unlink(missing_ok=True)  # доставленная копия больше не нужна
            except OSError:
                pass

    def _drop_job(self, job_id: str) -> None:
        """Задача больше не наша (disabled/удалена) — снять ВСЕ её записи
        из очереди доставки и уведомить владельца очереди (on_drop)."""
        with self._lock:
            self._entries = [e for e in self._entries if e["job_id"] != job_id]
        if self.on_drop is not None:
            try:
                self.on_drop(job_id)
            except Exception:
                log.warning("on_drop упал для задачи %s", job_id, exc_info=True)

    def pump(self) -> int:
        with self._lock:
            batch = list(self._entries)
        delivered = 0
        dropped: set[str] = set()  # задача снята в этом проходе — её записи не трогаем
        for entry in batch:
            if entry["job_id"] in dropped:
                continue  # без лишних POST/on_drop для уже дропнутой задачи
            r = self._deliver(entry)
            if r in ("ok", "ok_drop"):
                self._remove_delivered(entry)
                delivered += 1
            if r in ("drop", "ok_drop"):
                self._drop_job(entry["job_id"])
                dropped.add(entry["job_id"])
        return delivered

    def pump_one(self) -> bool:
        """Доставить одну (самую старую) запись немедленно — для отзывчивости
        сразу после рендера кадра, не дожидаясь фонового цикла."""
        with self._lock:
            entry = self._entries[0] if self._entries else None
        if entry is None:
            return False
        r = self._deliver(entry)
        if r in ("ok", "ok_drop"):
            self._remove_delivered(entry)
        if r in ("drop", "ok_drop"):
            self._drop_job(entry["job_id"])
        return r in ("ok", "ok_drop")

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()  # разбудить цикл, чтобы он сразу увидел stop

    def _loop(self) -> None:
        interval = 5.0
        while not self._stop_event.is_set():
            # спим прерываемо: add() ставит _wake для немедленной доставки,
            # иначе просыпаемся по интервалу бэкоффа
            self._wake.wait(timeout=interval)
            self._wake.clear()
            if self._stop_event.is_set():
                break
            try:
                delivered = self.pump()
            except Exception:
                log.warning("проход очереди доставки упал", exc_info=True)
                delivered = 0
            interval = 5.0 if delivered > 0 else min(interval * 2, 300.0)
