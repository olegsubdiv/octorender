import json
import os
import threading
from pathlib import Path

APP_NAME = "RenderManager"
APP_VERSION = "0.9.11-beta"  # бампается при каждом релизе (docs/RELEASE.md)

DEFAULT_SETTINGS = {
    "language": "ru",
    "extra_blender_paths": [],
    "port": 8720,
    "render_low_priority": True,
    "render_device": "AUTO",
    "udp_port": 8722,
    "claim_ttl_s": 60,
    "net_online": True,
    "farm_secret": "",
    "cache_limit_gb": 20,
    "delivery_grace_s": 600,
    "prepare_timeout_s": 900,
    # B7: именованные пресеты режимов запуска, {name, args}. Пресет НЕ
    # хранится в задаче ссылкой — выбор просто подставляет строку в
    # extra_args, поэтому переименование пресета не меняет уже созданные задачи
    "render_modes": [],
    # B10: внешний просмотрщик кадров; пусто — системное ассоциированное
    # приложение
    "viewer_app": "",
    # спека 2026-09-21: подробные логи (DEBUG) — для разбора «непонятного
    # поведения» на конкретной машине; выключены по умолчанию
    "debug_log": False,
    "auto_check_updates": True,
    "update_prereleases": "-" in APP_VERSION,
}

# Кэш разобранных настроек по пути файла: {путь: ((mtime_ns, size), settings)}.
# load_settings() зовётся из горячих мест — online() дёргается для каждого
# чужого кандидата в _next_job, а планировщик крутится с sleep(0.05), то есть
# 20 раз в секунду; плюс blender_available, on_announce на каждый анонс каждого
# пира, Discovery.online и RenderProcess.run. Без кэша это чтение и разбор
# JSON с диска десятки раз в секунду.
_cache: dict[str, tuple[tuple[int, int] | None, dict]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    """Сбросить кэш настроек (для тестов, которые пишут settings.json напрямую
    и не могут положиться на разрешение mtime)."""
    with _cache_lock:
        _cache.clear()


def data_dir() -> Path:
    root = os.environ.get("RMAN_DATA_DIR")
    if root:
        path = Path(root)
    else:
        path = Path(os.environ["LOCALAPPDATA"]) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def settings_path() -> Path:
    return data_dir() / "settings.json"


def _stamp(p: Path) -> tuple[int, int] | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _read_settings(p: Path) -> dict:
    settings = dict(DEFAULT_SETTINGS)
    if not p.exists():
        return settings
    try:
        loaded = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        # повреждённый файл: откладываем его и возвращаем значения по умолчанию
        bak = p.with_name(p.name + ".bak")
        try:
            if bak.exists():
                bak.unlink()
            p.rename(bak)
        except OSError:
            pass
        return dict(DEFAULT_SETTINGS)
    # Stage 2D: net_accept_jobs -> net_online (онлайн по умолчанию).
    # setdefault на loaded (а не на уже смёрженные с дефолтами settings) —
    # иначе значение из DEFAULT_SETTINGS всегда "занимало" бы новый ключ
    # первым, и migrated-значение молча терялось бы.
    if "net_accept_jobs" in loaded:
        loaded.setdefault("net_online", True)
        loaded.pop("net_accept_jobs", None)
    # queue_autostart/render_on — мёртвые ключи выпиленной фичи автозапуска
    # (тумблер рендера локален и живёт только в памяти узла); выбрасываем,
    # чтобы они не всплывали в /api/settings и в UI
    loaded.pop("queue_autostart", None)
    loaded.pop("render_on", None)
    settings.update(loaded)
    return settings


def load_settings() -> dict:
    p = settings_path()
    key = str(p)
    stamp = _stamp(p)
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] == stamp:
            return dict(hit[1])
    settings = _read_settings(p)
    # кэшируем, только если файл не изменился, пока мы его читали (иначе
    # положили бы устаревшее содержимое под свежим отпечатком). Путь с
    # повреждённым файлом переименовывает его в .bak и потому тоже не кэшируется.
    if _stamp(p) == stamp:
        with _cache_lock:
            _cache[key] = (stamp, dict(settings))
    return settings


def save_settings(settings: dict) -> None:
    p = settings_path()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(tmp, p)
    with _cache_lock:
        _cache.pop(str(p), None)
