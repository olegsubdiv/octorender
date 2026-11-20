"""Последний медленный воркер не превращает успешный проход владельца в ERROR."""
import hashlib
import time

import pytest

from rman.db import Database
from rman.net.claims import ClaimsRuntime
from rman.net.delivery import owner_receive_frame
from rman.queue_manager import QueueManager

LEGACY_ERROR = "процесс завершился, но остались неотрендеренные кадры"

@pytest.fixture
def owner(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path, node_id="owner", resolve_blender=lambda _: "blender")
    qm.claims = ClaimsRuntime(db, "owner", qm.bus)
    job = db.create_job(str(tmp_path / "scene.blend"), "Scene", 1, 2)
    db.update_job(job["id"], owner_id="owner", status="RENDERING",
                  output_override=str(tmp_path / "out" / "frame_####"), file_format="PNG")
    db.replace_frames(job["id"], 1, 2)
    output = tmp_path / "out" / "frame_0001.png"
    output.parent.mkdir()
    output.write_bytes(b"local-frame")
    db.update_frame(job["id"], 1, status="DONE", output_file=str(output), node_id="owner")
    db.update_frame(job["id"], 2, status="RENDERING", started_at=time.time() - 600)
    db.upsert_peer("worker", "Slow", "192.0.2.1", 8720, time.time(), "{}")
    db.upsert_claim(job["id"], 2, "worker", time.time() - 600)
    yield qm, job["id"]
    db.conn.close()

def deliver(qm, job_id):
    data = b"remote-frame"
    return owner_receive_frame(qm, job_id, 2, hashlib.sha256(data).hexdigest(), "worker", data)

def test_last_rendering_frame_waits_then_delivery_completes(owner):
    qm, job_id = owner
    qm._settle_own_job(job_id)
    assert qm.db.get_job(job_id)["status"] == "RENDERING"
    assert qm.db.get_job(job_id)["error"] is None
    assert deliver(qm, job_id)["ok"]
    assert qm.db.get_job(job_id)["status"] == "DONE"

@pytest.mark.parametrize("entry", ["settle", "maintain"])
def test_dead_worker_rendering_frame_requeues_without_touching_done(owner, entry):
    qm, job_id = owner
    first = qm.db.get_frame(job_id, 1)
    qm.db.upsert_peer("worker", "Slow", "192.0.2.1", 8720, time.time() - 1000, "{}")
    qm.claims.sweep(time.time())
    if entry == "settle":
        qm._settle_own_job(job_id)
    else:
        qm._maintain_own_render(job_id)
    assert qm.db.get_job(job_id)["status"] == "QUEUED"
    assert qm.db.get_frame(job_id, 2)["status"] == "PENDING"
    assert qm.db.get_frame(job_id, 1) == first

@pytest.mark.parametrize("error", [LEGACY_ERROR, "Blender crashed", "Не отрендерены кадры: 2"])
def test_only_legacy_incomplete_error_recovers_after_last_delivery(owner, error):
    qm, job_id = owner
    qm.db.update_job(job_id, status="ERROR", error=error)
    assert deliver(qm, job_id)["ok"]
    assert qm.db.get_job(job_id)["status"] == ("DONE" if error == LEGACY_ERROR else "ERROR")

@pytest.mark.parametrize("status", ["ERROR", "CANCELED"])
def test_late_delivery_preserves_real_terminal_status(owner, status):
    qm, job_id = owner
    qm.db.update_job(job_id, status=status, error="operator action or actual failure")
    deliver(qm, job_id)
    assert qm.db.get_job(job_id)["status"] == status

def test_idle_sweep_recovers_existing_legacy_error_with_all_files(owner):
    qm, job_id = owner
    deliver(qm, job_id)
    qm.db.update_job(job_id, status="ERROR", error=LEGACY_ERROR)
    qm._sweep_owner_completions()
    assert qm.db.get_job(job_id)["status"] == "DONE"
    assert qm.db.get_job(job_id)["error"] is None

def test_legacy_error_without_last_file_stays_error(owner):
    qm, job_id = owner
    qm.db.update_job(job_id, status="ERROR", error=LEGACY_ERROR)
    qm.db.update_frame(job_id, 2, status="DONE", output_file="missing.png", node_id="worker")
    qm._sweep_owner_completions()
    assert qm.db.get_job(job_id)["status"] == "ERROR"


@pytest.mark.parametrize("entry", ["settle", "maintain"])
@pytest.mark.parametrize("status", ["CANCELED", "ERROR", "DONE"])
def test_stale_maintenance_preserves_terminal_status_and_frames(owner, entry, status):
    qm, job_id = owner
    qm.db.drop_claims_of("worker")
    qm.db.update_job(job_id, status=status, error="terminal")
    before = qm.db.frames(job_id)
    if entry == "settle":
        qm._settle_own_job(job_id)
    else:
        qm._maintain_own_render(job_id)
    assert qm.db.get_job(job_id)["status"] == status
    assert qm.db.frames(job_id) == before


def test_legacy_file_disappearing_does_not_stop_sweep(owner, monkeypatch):
    from pathlib import Path
    qm, job_id = owner
    deliver(qm, job_id)
    qm.db.update_job(job_id, status="ERROR", error=LEGACY_ERROR)
    target = Path(qm.db.get_frame(job_id, 2)["output_file"])
    original = Path.stat
    original_is_file = Path.is_file
    # На Windows is_file может не вызывать Path.stat: успешную первую
    # проверку задаём явно, затем файл исчезает перед отдельным stat.
    def was_file(path, *args, **kwargs):
        return True if path == target else original_is_file(path, *args, **kwargs)
    monkeypatch.setattr(Path, "is_file", was_file)
    calls = 0
    def unstable_stat(path, *args, **kwargs):
        nonlocal calls
        if path == target:
            calls += 1
            if calls == 1:
                raise FileNotFoundError("file disappeared")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "stat", unstable_stat)
    qm._sweep_owner_completions()
    assert calls == 1
    assert qm.db.get_job(job_id)["status"] == "ERROR"


def test_cancel_during_final_file_check_is_not_overwritten(owner, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    import threading
    qm, job_id = owner
    deliver(qm, job_id)
    qm.db.update_job(job_id, status="ERROR", error=LEGACY_ERROR)
    target = Path(qm.db.get_frame(job_id, 2)["output_file"])
    original = Path.stat
    checking, release, cancel_started, canceled = (threading.Event() for _ in range(4))
    def held_stat(path, *args, **kwargs):
        if path == target and not checking.is_set():
            checking.set()
            assert release.wait(3)
        return original(path, *args, **kwargs)
    def cancel():
        cancel_started.set()
        qm.db.update_job(job_id, status="CANCELED")
        canceled.set()
    monkeypatch.setattr(Path, "stat", held_stat)
    with ThreadPoolExecutor(2) as pool:
        completion = pool.submit(qm.owner_completion_check, job_id)
        try:
            assert checking.wait(3)
            cancellation = pool.submit(cancel)
            assert cancel_started.wait(3)
            canceled.wait(0.1)
        finally:
            release.set()
        completion.result(timeout=3)
        cancellation.result(timeout=3)
    assert qm.db.get_job(job_id)["status"] == "CANCELED"
