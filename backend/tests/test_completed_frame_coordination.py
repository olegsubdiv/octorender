"""Регрессии живой фермы: готовые файлы не становятся работой нового воркера."""
import hashlib
import json
import time
from pathlib import Path

import pytest
from PIL import Image

from rman.db import Database
from rman.net.claims import ClaimsRuntime
from rman.net.delivery import owner_receive_frame
from rman.net.replication import apply_event, frame_event, job_event, merge_snapshot
from rman.net.service import NetworkService
from rman.queue_manager import QueueManager


def make_manager(tmp_path, *, owner="owner", current="owner", end=5):
    db = Database(tmp_path / "queue.sqlite3", node_id=current)
    job = db.create_job(str(tmp_path / "scene.blend"), "Scene", 1, end)
    out = tmp_path / "out"
    out.mkdir()
    db.update_job(job["id"], owner_id=owner, file_format="PNG",
                  manifest_json=json.dumps([{"relpath": "scene.blend"}]),
                  output_override=str(out / "f_####"), scenes_json=json.dumps([
                      {"name": "Scene", "output_path": str(out / "f_####"),
                       "composite_linked": True}]))
    qm = QueueManager(db, data_dir=tmp_path, node_id=current,
                      resolve_blender=lambda _: "blender",
                      peers_provider=lambda: [{"node_id": "other", "last_seen": time.time()}])
    qm.claims = ClaimsRuntime(db, current, qm.bus)
    return db, qm, db.get_job(job["id"]), out


def test_existing_files_registered_before_enabling_and_announced(tmp_path):
    db, qm, job, out = make_manager(tmp_path)
    db.update_job(job["id"], enabled=0)
    for frame in (1, 2, 3):
        Image.new("RGB", (2, 2)).save(out / f"f_{frame:04d}.png")
    (out / "f_0004.png").touch()  # заглушка не является готовым кадром
    events = []
    qm.bus.subscribe(events.append)

    qm.set_job_enabled(job["id"], True)

    assert [f["status"] for f in db.frames(job["id"])] == [
        "DONE", "DONE", "DONE", "PENDING", "PENDING"]
    for frame in (1, 2, 3):
        row = db.get_frame(job["id"], frame)
        assert row["node_id"] == "owner"
        assert row["started_at"] is None
        assert row["finished_at"] == (out / f"f_{frame:04d}.png").stat().st_mtime
    frames = [i for i, event in enumerate(events) if event["type"] == "frame_repl"]
    enabled = next(i for i, event in enumerate(events)
                   if event["type"] == "job_update" and event["job"]["enabled"])
    assert len(frames) == 3 and max(frames) < enabled


@pytest.mark.parametrize("foreign,composite", [(True, True), (False, False)])
def test_existing_file_scan_respects_owner_and_composite(tmp_path, foreign, composite):
    db, qm, job, out = make_manager(tmp_path, owner="remote" if foreign else "owner")
    db.update_job(job["id"], scenes_json=json.dumps([
        {"name": "Scene", "composite_linked": composite, "output_path": str(out / "f_####")}]))
    (out / "f_0001.png").write_bytes(b"old-image")
    assert qm._record_existing_frames(job["id"]) == 0
    assert db.get_frame(job["id"], 1)["status"] == "PENDING"


async def test_worker_skips_done_received_during_running_pass(tmp_path):
    db, qm, job, _ = make_manager(tmp_path, current="worker")
    svc = NetworkService(db, qm, "worker", claims=qm.claims)
    work = tmp_path / "work"
    output = work / "out"
    computed = []
    skipped = []

    class Runner:
        def __init__(self, argv, log_path):
            self.argv, self.killed = argv, False

        def kill(self):
            self.killed = True

        async def run(self, on_event):
            output.mkdir(parents=True, exist_ok=True)
            for frame in range(int(self.argv[self.argv.index("-s") + 1]),
                               int(self.argv[self.argv.index("-e") + 1]) + 1):
                path = output / f"frame_{frame:04d}.png"
                if path.exists():
                    skipped.append(frame)
                    on_event({"type": "skipped", "frame": frame, "path": str(path)})
                    continue
                on_event({"type": "frame", "frame": frame})
                if frame == 1:
                    svc.handle_remote_event({"type": "frame_update", "job_id": job["id"],
                                             "frame": 3, "fields": {"status": "DONE"}})
                    assert (output / "frame_0003.png").stat().st_size == 0
                computed.append(frame)
                path.write_bytes(b"rendered")
                on_event({"type": "saved", "path": str(path)})
            return 0

    qm.runner_factory = Runner
    await qm._run_job(job, prepared=(Path("blender"), work))

    assert computed == [1, 2, 4, 5]
    assert skipped == [3]
    assert db.get_frame(job["id"], 3)["status"] == "DONE"
    assert not (output / "frame_0003.png").exists()  # заглушка убрана в finally


async def test_done_race_at_frame_start_reschedules_without_error(tmp_path):
    db, qm, job, _ = make_manager(tmp_path, current="worker", end=2)
    work = tmp_path / "work"
    starts = []

    class Runner:
        def __init__(self, argv, log_path):
            self.start = int(argv[argv.index("-s") + 1])
            self.killed = False
            starts.append(self.start)

        def kill(self):
            self.killed = True

        async def run(self, on_event):
            if self.start == 1:
                db.apply_frame_update(job["id"], 1, status="DONE")
                on_event({"type": "frame", "frame": 1})
                assert self.killed
                return -9
            on_event({"type": "frame", "frame": 2})
            p = work / "out" / "frame_0002.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"rendered")
            on_event({"type": "saved", "path": str(p)})
            return 0

    qm.runner_factory = Runner
    await qm._run_job(job, prepared=(Path("blender"), work))

    assert starts == [1, 2]
    assert db.frame_counts(job["id"])["done"] == 2
    assert db.get_job(job["id"])["status"] != "ERROR"


async def test_worker_cleans_own_unfinished_frame_after_pass_with_no_holes(tmp_path):
    db, qm, job, _ = make_manager(tmp_path, current="worker", end=2)
    db.update_frame(job["id"], 2, status="RENDERING", node_id="other")
    db.upsert_claim(job["id"], 2, "other", time.time())

    class Runner:
        def __init__(self, argv, log_path):
            pass

        def kill(self):
            pass

        async def run(self, on_event):
            on_event({"type": "frame", "frame": 1})
            return 0  # проход кончился без Saved: и без новых PENDING-дыр

    qm.runner_factory = Runner
    await qm._run_job(job, prepared=(Path("blender"), tmp_path / "work"))

    assert db.get_frame(job["id"], 1)["status"] == "PENDING"
    assert db.get_frame(job["id"], 2)["status"] == "RENDERING"


async def test_worker_rerenders_old_output_after_owner_generation_reset(tmp_path):
    db, qm, job, _ = make_manager(tmp_path, current="worker", end=1)
    work = tmp_path / "work"
    output = work / "out" / "frame_0001.png"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"old generation image")
    db.update_frame(job["id"], 1, status="DONE", output_file=str(output))
    assert db.reset_frame_if_done(job["id"], 1, status="PENDING", output_file=None)
    qm.peers_provider = lambda: [{"node_id": "owner", "last_seen": time.time()}]
    deliveries = []
    qm.delivery = type("Delivery", (), {
        "add": lambda self, *args, **kwargs: deliveries.append((args, kwargs)),
        "pending_count": lambda self, job_id=None: len(deliveries)})()
    computed, skipped = [], []

    class Runner:
        def __init__(self, argv, log_path):
            pass

        def kill(self):
            pass

        async def run(self, on_event):
            if output.exists():
                skipped.append(1)
                on_event({"type": "skipped", "frame": 1, "path": str(output)})
            else:
                computed.append(1)
                on_event({"type": "frame", "frame": 1})
                output.write_bytes(b"new generation image")
                on_event({"type": "saved", "path": str(output)})
            return 0

    qm.runner_factory = Runner
    await qm._run_job(job, prepared=(Path("blender"), work))

    assert computed == [1] and skipped == []
    assert output.read_bytes() == b"new generation image"
    assert db.get_frame(job["id"], 1)["generation"] == 1
    assert db.get_frame(job["id"], 1)["status"] == "DONE"
    assert len(deliveries) == 1 and deliveries[0][1]["generation"] == 1


async def test_owner_generation_reset_preserves_real_output(tmp_path):
    db, qm, job, out = make_manager(tmp_path, end=1)
    output = out / "f_0001.png"
    Image.new("RGB", (2, 2)).save(output)
    original = output.read_bytes()
    db.update_frame(job["id"], 1, generation=1)
    qm.runner_factory = lambda *args: pytest.fail("готовый кадр владельца не рендерится")

    await qm._run_job(job)

    assert output.read_bytes() == original
    assert db.get_frame(job["id"], 1)["status"] == "DONE"


def test_existing_owner_file_repairs_remote_path_without_losing_provenance(tmp_path):
    db, qm, job, out = make_manager(tmp_path, end=1)
    output = out / "f_0001.png"
    Image.new("RGB", (2, 2)).save(output)
    db.update_frame(job["id"], 1, status="DONE", output_file="remote/work.png",
                    node_id="original-worker", started_at=10.0, finished_at=20.0,
                    generation=2, delivered=0)
    events = []
    qm.bus.subscribe(events.append)

    qm._record_existing_frames(job["id"], publish=True)

    row = db.get_frame(job["id"], 1)
    assert row["status"] == "DONE"
    assert row["output_file"] == str(output) and row["delivered"] == 1
    assert row["node_id"] == "original-worker"
    assert row["started_at"] == 10.0 and row["finished_at"] == 20.0
    assert row["generation"] == 2
    event = next(event for event in events if event["type"] == "frame_repl")
    assert event["fields"]["output_file"] == str(output)
    assert event["fields"]["generation"] == 2


def test_duplicate_delivery_acknowledges_existing_owner_file_and_closes_job(tmp_path):
    db, qm, job, out = make_manager(tmp_path, end=1)
    jid = job["id"]
    db.update_job(jid, status="RENDERING")
    output = out / "f_0001.png"
    Image.new("RGB", (2, 2)).save(output)
    original = output.read_bytes()
    worker_result = frame_event(jid, 1, {"status": "DONE", "node_id": "worker",
                                        "output_file": "remote/work.png", "delivered": 0})
    assert apply_event(db, worker_result)
    assert qm.job_out(jid)["frames_done"] == 1
    assert qm.job_out(jid)["frames_awaiting_delivery"] == 1
    qm.owner_completion_check(jid)
    assert qm.job_out(jid)["status"] == "RENDERING"

    sha = hashlib.sha256(original).hexdigest()
    assert owner_receive_frame(qm, jid, 1, sha, "worker", original) == {
        "ok": True, "duplicate": True,
    }
    late_job = job_event({**db.get_job(jid), "status": "RENDERING",
                          "rev": db.get_job(jid)["rev"] + 1, "rev_origin": "worker"})
    assert merge_snapshot(db, {"jobs": [late_job["job"]], "frames": [worker_result]}) == 0
    row = db.get_frame(jid, 1)
    assert row["delivered"] == 1 and row["output_file"] == str(output)
    assert qm.job_out(jid)["status"] == "DONE"
    assert qm.job_out(jid)["frames_awaiting_delivery"] == 0
    assert output.read_bytes() == original


@pytest.mark.parametrize("restart", [False, True])
def test_idle_owner_recovers_reset_frame_with_old_live_claim(tmp_path, restart):
    db, qm, job, out = make_manager(tmp_path, end=1)
    jid = job["id"]
    db.update_job(jid, status="RENDERING")
    output = out / "f_0001.png"
    Image.new("RGB", (2, 2)).save(output)
    original = output.read_bytes()
    db.update_frame(jid, 1, status="PENDING", delivered=0, generation=2)
    now = time.time()
    db.upsert_peer("other", "Other", "127.0.0.1", 8720, now, "{}")
    db.upsert_claim(jid, 1, "other", now - 3600)
    assert not qm._has_free_frame(jid)

    if restart:
        qm = QueueManager(db, tmp_path, lambda _: "blender", node_id="owner")
    else:
        qm._sweep_owner_completions()
    sha = hashlib.sha256(original).hexdigest()
    assert owner_receive_frame(qm, jid, 1, sha, "other", original, generation=1)["stale"]
    job_out = qm.job_out(jid)
    assert (job_out["status"], job_out["frames_done"]) == ("DONE", 1)
    assert db.get_frame(jid, 1)["generation"] == 2
    assert output.read_bytes() == original


def test_truncated_png_does_not_acknowledge_delivery_or_block_requeue(tmp_path):
    db, qm, job, out = make_manager(tmp_path, end=1)
    jid = job["id"]
    db.update_job(jid, status="RENDERING")
    output = out / "f_0001.png"
    Image.new("RGB", (2, 2)).save(output)
    output.write_bytes(output.read_bytes()[:-12])   # нет завершающего блока PNG
    now = time.time()
    db.upsert_peer("other", "Other", "127.0.0.1", 8720, now, "{}")
    db.upsert_claim(jid, 1, "other", now - 3600)
    db.update_frame(jid, 1, status="DONE", delivered=0, node_id="other",
                    output_file="remote/work.png")

    result = owner_receive_frame(qm, jid, 1, "bad-hash", "other", b"invalid")
    assert not result["ok"]
    qm._delivery_grace_s = 0
    qm._sweep_owner_completions()

    assert (qm.job_out(jid)["status"], qm.job_out(jid)["frames_done"]) == ("QUEUED", 0)
    assert db.get_frame(jid, 1)["generation"] == 1
    assert not db.claims(jid)
