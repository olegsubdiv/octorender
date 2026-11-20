import json
import pytest
from pathlib import Path
from rman import config


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    # тесты пишут settings.json напрямую и не могут полагаться на разрешение
    # mtime — кэш сбрасываем до и после каждого теста
    config.clear_cache()
    yield
    config.clear_cache()


def test_defaults_when_no_file(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    s = config.load_settings()
    assert s["language"] == "ru"
    assert s["port"] == 8720
    assert s["render_low_priority"] is True
    assert s["udp_port"] == 8722
    assert s["claim_ttl_s"] == 60
    assert s["net_online"] is True
    assert s["cache_limit_gb"] == 20


def test_net_online_defaults_true_and_migrates(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    # старый файл с net_accept_jobs=True должен дать net_online=True
    (tmp_path / "settings.json").write_text(
        '{"net_accept_jobs": true}', encoding="utf-8")
    s = config.load_settings()
    assert s["net_online"] is True
    assert "net_accept_jobs" not in s


def test_dead_autostart_keys_are_dropped(tmp_path, monkeypatch):
    # автозапуск выпилен: render_on — локальное состояние узла, живёт в памяти.
    # Старые ключи не должны всплывать ни в /api/settings, ни в UI.
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text(
        '{"queue_autostart": true, "render_on": true}', encoding="utf-8")
    s = config.load_settings()
    assert "queue_autostart" not in s
    assert "render_on" not in s


def test_settings_are_cached_until_the_file_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    config.settings_path().write_text('{"language": "en"}', encoding="utf-8")
    reads = {"n": 0}
    real_read_text = Path.read_text

    def counting_read_text(self, *a, **kw):
        if self.name == "settings.json":
            reads["n"] += 1
        return real_read_text(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    assert config.load_settings()["language"] == "en"
    assert reads["n"] == 1
    for _ in range(5):
        assert config.load_settings()["language"] == "en"
    assert reads["n"] == 1, "повторные вызовы не должны ходить на диск"


def test_save_settings_invalidates_the_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    config.load_settings()                     # прогреть кэш
    s = config.load_settings()
    s["language"] = "en"
    config.save_settings(s)
    assert config.load_settings()["language"] == "en"


def test_cached_result_is_a_copy(tmp_path, monkeypatch):
    # вызывающий, правящий результат (так делает test_renderer), не должен
    # испортить закэшированный снимок
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    first = config.load_settings()
    first["language"] = "xx"
    assert config.load_settings()["language"] == "ru"


def test_roundtrip_and_unknown_keys_preserved(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    s = config.load_settings()
    s["language"] = "en"
    s["future_key"] = 42
    config.save_settings(s)
    s2 = config.load_settings()
    assert s2["language"] == "en"
    assert s2["future_key"] == 42

def test_corrupt_settings_returns_defaults_and_backs_up(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    config.settings_path().write_text("{ not valid json", encoding="utf-8")
    s = config.load_settings()
    assert s["language"] == "ru"
    assert s["port"] == 8720
    assert (tmp_path / "settings.json.bak").exists()


def test_data_dir_created(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path / "sub"))
    assert config.data_dir().exists()


def test_new_settings_defaults():
    # B7 (пресеты режимов запуска) и B10 (внешний просмотрщик кадров) —
    # оба выключены/пусты по умолчанию, без миграции.
    from rman.config import DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS["render_modes"] == []
    assert DEFAULT_SETTINGS["viewer_app"] == ""
