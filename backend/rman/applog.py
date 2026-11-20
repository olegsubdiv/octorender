"""Лог приложения: RotatingFileHandler в `<data_dir>/logs/app.log`.

Диагностика в поле сводилась к чтению логов Blender — своего лога у приложения
не было, а исключения в фоновых потоках глотались молча (`except Exception:
pass`). Поведение проглатывания сознательно НЕ меняется: фоновый поток не
должен умирать от единичной ошибки. Добавляется только запись, чтобы «почему-то
не работает» можно было разобрать по факту, а не воспроизводить вслепую.
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

log = logging.getLogger("rman")

_configured = False


def setup(data_dir: Path) -> logging.Logger:
    """Идемпотентно: повторный вызов не плодит хендлеры (build_app зовётся и в
    тестах, и из main)."""
    global _configured
    if _configured:
        return log
    logs = Path(data_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        logs / "app.log", maxBytes=5 * 1024 * 1024, backupCount=3,
        encoding="utf-8", errors="replace")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False  # не дублируем в корневой логгер uvicorn
    _configured = True
    return log


def apply_level(debug: bool) -> None:
    """Спека 2026-09-21: настройка `debug_log` включает DEBUG-точки
    (планировщик, репликация, подготовка чужих задач). Зовётся при старте и
    после PUT /api/settings — без перезапуска."""
    log.setLevel(logging.DEBUG if debug else logging.INFO)
