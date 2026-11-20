import hashlib

import pytest

from rman import updater

BIG = b"MZ" + b"\0" * (1024 * 1024 + 10)


def test_exe_path_none_when_not_frozen():
    assert updater.exe_path() is None


def test_stage_and_swap_replaces_exe_and_keeps_old(tmp_path):
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZold")
    updater.stage_and_swap(exe, BIG, hashlib.sha256(BIG).hexdigest())
    assert exe.read_bytes() == BIG
    assert updater.old_path(exe).read_bytes() == b"MZold"
    assert not updater.new_path(exe).exists()


def test_stage_and_swap_bad_sha_touches_nothing(tmp_path):
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZold")
    with pytest.raises(updater.UpdateError, match="sha256"):
        updater.stage_and_swap(exe, BIG, "00" * 32)
    assert exe.read_bytes() == b"MZold"
    assert not updater.new_path(exe).exists()
    assert not updater.old_path(exe).exists()


def test_stage_and_swap_rejects_small_or_non_pe(tmp_path):
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZold")
    small = b"MZ" + b"\0" * 100
    with pytest.raises(updater.UpdateError, match="мал"):
        updater.stage_and_swap(exe, small, hashlib.sha256(small).hexdigest())
    nonpe = b"XX" + b"\0" * (1024 * 1024 + 10)
    with pytest.raises(updater.UpdateError, match="исполняемым"):
        updater.stage_and_swap(exe, nonpe, hashlib.sha256(nonpe).hexdigest())
    assert exe.read_bytes() == b"MZold"


def test_cleanup_old_removes_leftovers(tmp_path):
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZ")
    updater.old_path(exe).write_bytes(b"x")
    updater.new_path(exe).write_bytes(b"y")
    updater.cleanup_old(exe)
    assert exe.exists()
    assert not updater.old_path(exe).exists()
    assert not updater.new_path(exe).exists()


def test_spawn_relauncher_runs_exe_with_wait_env(tmp_path, monkeypatch):
    calls = {}

    class FakeProc:
        pid = 777

        def poll(self):
            return None

    def fake_popen(argv, **kw):
        calls["argv"] = argv; calls["kw"] = kw
        return FakeProc()
    monkeypatch.setenv("_MEIPASS2", "C:/tmp/_MEI1"); monkeypatch.setenv("_PYI_ARCHIVE_FILE", "x")
    monkeypatch.setattr(updater.subprocess, "Popen", fake_popen)
    exe = tmp_path / "OctoRender.exe"
    proc = updater.spawn_relauncher(exe, pid=4242)
    assert proc.pid == 777
    assert calls["argv"] == [str(exe)]
    assert calls["kw"]["env"][updater.WAIT_PID_ENV] == f"4242,{updater.os.getppid()}"
    # мусор бутлоадера не наследуется — иначе новый exe возьмёт чужую _MEI-папку
    assert "_MEIPASS2" not in calls["kw"]["env"]
    assert not any(k.startswith("_PYI_") for k in calls["kw"]["env"])
    assert calls["kw"]["creationflags"] & updater.CREATE_BREAKAWAY_FROM_JOB


def test_wait_for_predecessor_waits_and_clears_env(monkeypatch):
    import psutil
    monkeypatch.setenv(updater.WAIT_PID_ENV, "4242")
    alive = {"n": 3}

    def fake_exists(pid):
        alive["n"] -= 1
        return alive["n"] > 0
    monkeypatch.setattr(psutil, "pid_exists", fake_exists)
    monkeypatch.setattr(updater.time, "sleep", lambda s: None)
    updater.wait_for_predecessor(timeout_s=5)
    assert updater.WAIT_PID_ENV not in updater.os.environ
    assert alive["n"] <= 0


def test_wait_for_predecessor_noop_without_env(monkeypatch):
    monkeypatch.delenv(updater.WAIT_PID_ENV, raising=False)
    updater.wait_for_predecessor()  # не падает и ничего не ждёт


def test_breakaway_flag_set_on_job():
    from rman import win_job
    assert win_job.JOB_OBJECT_LIMIT_BREAKAWAY_OK == 0x00000800
    assert updater.CREATE_BREAKAWAY_FROM_JOB == 0x01000000


def test_is_onefile_distinguishes_meipass(tmp_path, monkeypatch):
    import sys
    exe = tmp_path / "app" / "OctoRender.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(updater, "exe_path", lambda: exe)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "app" / "_internal"), raising=False)
    assert updater.is_onefile() is False
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "Temp" / "_MEI123"), raising=False)
    assert updater.is_onefile() is True
