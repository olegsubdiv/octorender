import logging
from pathlib import Path

from rman import applog


def test_setup_creates_log_and_records(tmp_path, monkeypatch):
    monkeypatch.setattr(applog, "_configured", False)
    monkeypatch.setattr(applog.log, "handlers", [])
    log = applog.setup(tmp_path)
    log.warning("проверка записи")
    for h in log.handlers:
        h.flush()
    text = (tmp_path / "logs" / "app.log").read_text(encoding="utf-8")
    assert "проверка записи" in text
    assert "WARNING" in text


def test_apply_level_switches_debug(monkeypatch):
    monkeypatch.setattr(applog.log, "level", logging.INFO)
    applog.apply_level(True)
    assert applog.log.level == logging.DEBUG
    applog.apply_level(False)
    assert applog.log.level == logging.INFO


def test_setup_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(applog, "_configured", False)
    monkeypatch.setattr(applog.log, "handlers", [])
    applog.setup(tmp_path)
    n = len(applog.log.handlers)
    applog.setup(tmp_path)
    assert len(applog.log.handlers) == n, "повторный вызов не должен плодить хендлеры"
