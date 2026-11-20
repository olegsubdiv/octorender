import json
import time
from pathlib import Path

from . import blender_sync, files


def blender_mm(blender_id: str | None) -> str | None:
    """Мажор.минор версии Blender задачи из её blender_id. blender_id — это id
    выбранной по умолчанию сборки (см. blender_versions.scan): у установленной
    это полная версия ("5.2.1"), у портативной кэшированной — "cached-5.2".
    ensure_blender ждёт строку "maj.min", поэтому снимаем префикс cached- и
    берём первые две компоненты. Версия файла в задаче отдельно не хранится."""
    if not blender_id:
        return None
    v = blender_id[len("cached-"):] if blender_id.startswith("cached-") else blender_id
    parts = v.split(".")
    if len(parts) < 2:
        return None
    return ".".join(parts[:2])


def prepare_remote_job(
    job: dict, *, cache, peers: list[dict], blenders_dir: Path, work_root: Path,
    progress=lambda msg: None,
    deadline: float | None = None,
    should_abort=lambda: False,
    ensure_blender=blender_sync.ensure_blender,
    ensure_files=files.ensure_files,
    materialize=files.materialize_job,
) -> tuple[Path, Path] | tuple[None, str]:
    """Подготовка чужой задачи к рендеру на этом узле: обеспечить нужную версию
    Blender, скачать файлы манифеста (владелец первым) в кэш, собрать рабочую
    папку work_root/<job_id>. Возвращает (blender_exe, work_dir) при успехе или
    (None, причина) при отказе — вызывающий тогда локально пропускает задачу на
    время (у других узлов может получиться), НЕ переводя её в ERROR в реплике.
    `progress` зовётся с русскими сообщениями фаз (для панели текущего рендера).

    `deadline` — момент `time.monotonic()`, после которого подготовка сдаётся;
    `should_abort()` — «рендер выключили, бросай». Оба проверяются МЕЖДУ фазами.

    Честное ограничение: уже начатый HTTP-запрос это не прерывает, поэтому
    одиночный зависший чанк по-прежнему может стоить до своего таймаута (30 с).
    Смысл в предсказуемой верхней границе: без неё зависшая подготовка держала
    run_loop и узел не рендерил в том числе свои задачи."""
    def _stop() -> str | None:
        if should_abort():
            return "Рендер выключен — подготовка прервана"
        if deadline is not None and time.monotonic() > deadline:
            return "Подготовка задачи не уложилась в отведённое время"
        return None

    manifest = json.loads(job.get("manifest_json") or "[]")
    if not manifest:
        return None, "У задачи нет манифеста файлов — нечего готовить"

    mm = blender_mm(job.get("blender_id"))
    if not mm:
        return None, "Не удалось определить версию Blender для задачи"

    if (stop := _stop()):
        return None, stop
    progress(f"Получение Blender {mm}…")
    exe = ensure_blender(mm, blenders_dir, cache, peers)
    if exe is None:
        return None, f"Не удалось получить Blender {mm} ни у одного узла"

    if (stop := _stop()):
        return None, stop
    progress("Скачивание файлов задачи…")
    ok, reason = ensure_files(cache, manifest, peers, owner_id=job.get("owner_id"))
    if not ok:
        return None, reason or "Не удалось скачать файлы задачи"

    if (stop := _stop()):
        return None, stop
    progress("Подготовка рабочей папки…")
    work_dir = Path(work_root) / job["id"]
    try:
        materialize(cache, manifest, work_dir)
    except Exception as e:
        return None, f"Не удалось подготовить рабочую папку: {e}"

    return Path(exe), work_dir
