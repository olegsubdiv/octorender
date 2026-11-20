import hashlib
import time
from pathlib import Path

import pytest
from rman import renderer
from rman.db import Database
from rman.models import FrameStatus, JobStatus
from rman.net import delivery
from rman.queue_manager import QueueManager


# --- renderer.ext_for_format ---

@pytest.mark.parametrize("fmt,ext", [
    ("PNG", ".png"),
    ("JPEG", ".jpg"),
    ("OPEN_EXR", ".exr"),
    ("OPEN_EXR_MULTILAYER", ".exr"),
    ("TIFF", ".tif"),
    ("TARGA", ".tga"),
    ("BMP", ".bmp"),
    ("WEBP", ".webp"),
    ("SOME_UNKNOWN_FORMAT", ".png"),
    (None, ".png"),
])
def test_ext_for_format(fmt, ext):
    assert renderer.ext_for_format(fmt) == ext


# --- delivery.frame_filename ---

def test_frame_filename_hash_template():
    assert delivery.frame_filename("C:/r/shot_####", 7, "PNG") == "shot_0007.png"


def test_frame_filename_dir_like_output():
    assert delivery.frame_filename("//out/", 7, "PNG") == "0007.png"


def test_frame_filename_none_output():
    assert delivery.frame_filename(None, 7, "PNG") == "0007.png"


def test_frame_filename_no_hash_no_ext():
    assert delivery.frame_filename("C:/r/name", 7, "PNG") == "name0007.png"


def test_frame_filename_hash_with_explicit_ext():
    assert delivery.frame_filename("C:/r/x_####.png", 7, "PNG") == "x_0007.png"


def test_frame_filename_padding_matches_hash_count():
    assert delivery.frame_filename("C:/r/shot_##", 7, "PNG") == "shot_07.png"


def test_frame_filename_backslash_dir_like():
    assert delivery.frame_filename("C:\\out\\", 3, "PNG") == "0003.png"


def test_frame_filename_multiple_hash_runs_uses_last():
    # как в самом Blender: только ПОСЛЕДНЯЯ серия # заменяется номером,
    # остальные серии остаются в имени буквально
    assert delivery.frame_filename("a_##_b_####", 7, "PNG") == "a_##_b_0007.png"


# --- delivery.owner_receive_frame ---

@pytest.fixture
def qm(tmp_path):
    db = Database(tmp_path / "owner.sqlite3")
    m = QueueManager(db, data_dir=tmp_path,
                     resolve_blender=lambda bid: "C:/fake/blender.exe",
                     node_id="owner-node")
    yield m
    m.stop()


def _owned_job(qm, tmp_path, *, owner_id="owner-node"):
    out_dir = tmp_path / "out"
    job = qm.db.create_job("C:/proj/s.blend", "Scene", 1, 3,
                           output_override=str(out_dir / "frame_####"))
    qm.db.update_job(job["id"], owner_id=owner_id, file_format="PNG",
                     scenes_json='[{"name":"Scene","frame_start":1,"frame_end":3,'
                                 '"camera":null,"engine":"CYCLES",'
                                 '"output_path":"' + str(out_dir).replace("\\", "/") +
                                 '/frame_####","file_format":"PNG"}]')
    return qm.db.get_job(job["id"])


def test_owner_receive_frame_happy_path(qm, tmp_path):
    job = _owned_job(qm, tmp_path)
    data = b"pixel bytes"
    sha = hashlib.sha256(data).hexdigest()
    result = delivery.owner_receive_frame(qm, job["id"], 2, sha, "worker-node", data)
    assert result == {"ok": True}

    frames = {f["frame"]: f for f in qm.db.frames(job["id"])}
    fr = frames[2]
    assert fr["status"] == FrameStatus.DONE.value
    assert fr["node_id"] == "worker-node"
    assert fr["delivered"] == 1
    out_file = Path(fr["output_file"])
    assert out_file.exists()
    assert out_file.read_bytes() == data
    assert out_file.name == "frame_0002.png"


def test_owner_receive_frame_uses_output_resolved_over_raw_template(qm, tmp_path):
    # B6 потребитель: воркер шлёт кадр по своему локальному временному пути —
    # владелец кладёт его по СВОЕМУ эффективному (раскрытому) шаблону.
    # Сырой output_override с токенами тут литерал "{scene}", по нему кадр
    # лёг бы не туда (или мимо папки вовсе)
    out_dir = tmp_path / "resolved"
    job = qm.db.create_job("C:/proj/s.blend", "Scene", 1, 3,
                           output_override="//never/{scene}/frame_####")
    qm.db.update_job(job["id"], owner_id="owner-node", file_format="PNG",
                     output_resolved=str(out_dir / "frame_####"),
                     scenes_json='[{"name":"Scene","frame_start":1,"frame_end":3,'
                                 '"camera":null,"engine":"CYCLES",'
                                 '"output_path":"//fallback/","file_format":"PNG"}]')
    job = qm.db.get_job(job["id"])
    data = b"pixel bytes"
    sha = hashlib.sha256(data).hexdigest()
    result = delivery.owner_receive_frame(qm, job["id"], 2, sha, "worker-node", data)
    assert result == {"ok": True}
    frames = {f["frame"]: f for f in qm.db.frames(job["id"])}
    out_file = Path(frames[2]["output_file"])
    assert out_file.parent == out_dir
    assert out_file.name == "frame_0002.png"


def test_owner_receive_frame_duplicate_does_not_overwrite(qm, tmp_path):
    job = _owned_job(qm, tmp_path)
    data = b"first bytes"
    sha = hashlib.sha256(data).hexdigest()
    r1 = delivery.owner_receive_frame(qm, job["id"], 1, sha, "worker-a", data)
    assert r1 == {"ok": True}
    fr = {f["frame"]: f for f in qm.db.frames(job["id"])}[1]
    out_file = Path(fr["output_file"])
    mtime_before = out_file.stat().st_mtime
    content_before = out_file.read_bytes()

    other_data = b"second bytes, different content, different node"
    other_sha = hashlib.sha256(other_data).hexdigest()
    r2 = delivery.owner_receive_frame(qm, job["id"], 1, other_sha, "worker-b",
                                      other_data)
    assert r2 == {"ok": True, "duplicate": True}
    assert out_file.stat().st_mtime == mtime_before
    assert out_file.read_bytes() == content_before


def test_owner_receive_frame_bad_hash(qm, tmp_path):
    job = _owned_job(qm, tmp_path)
    data = b"actual bytes"
    wrong_sha = hashlib.sha256(b"other bytes").hexdigest()
    result = delivery.owner_receive_frame(qm, job["id"], 3, wrong_sha,
                                          "worker-node", data)
    assert result["ok"] is False
    assert "error" in result
    frames = {f["frame"]: f for f in qm.db.frames(job["id"])}
    assert frames[3]["status"] != FrameStatus.DONE.value


def test_owner_receive_frame_back_to_back_second_call_is_duplicate(qm, tmp_path):
    # атомарный гейт (mark_frame_done_if_not): два вызова подряд для одного
    # кадра — второй проигрывает conditional UPDATE, ровно один файл на диске
    job = _owned_job(qm, tmp_path)
    data1 = b"delivery number one"
    sha1 = hashlib.sha256(data1).hexdigest()
    r1 = delivery.owner_receive_frame(qm, job["id"], 1, sha1, "worker-a", data1)
    assert r1 == {"ok": True}

    data2 = b"delivery number two, from a slower duplicate worker"
    sha2 = hashlib.sha256(data2).hexdigest()
    r2 = delivery.owner_receive_frame(qm, job["id"], 1, sha2, "worker-b", data2)
    assert r2 == {"ok": True, "duplicate": True}

    fr = {f["frame"]: f for f in qm.db.frames(job["id"])}[1]
    assert fr["node_id"] == "worker-a"  # первый победитель не перезаписан
    out_dir = Path(fr["output_file"]).parent
    matching = list(out_dir.glob("frame_0001.*"))
    assert len(matching) == 1
    assert matching[0].read_bytes() == data1


def test_owner_receive_frame_foreign_owner_raises(qm, tmp_path):
    job = _owned_job(qm, tmp_path, owner_id="some-other-node")
    data = b"bytes"
    sha = hashlib.sha256(data).hexdigest()
    with pytest.raises(ValueError):
        delivery.owner_receive_frame(qm, job["id"], 1, sha, "worker-node", data)


def test_owner_receive_frame_unknown_job_raises(qm):
    with pytest.raises(ValueError):
        delivery.owner_receive_frame(qm, "no-such-job", 1, "x" * 64,
                                     "worker-node", b"data")


def test_old_delivery_after_reset_has_no_side_effects(qm, tmp_path):
    job = _owned_job(qm, tmp_path)
    path = tmp_path / "out" / "frame_0001.png"
    path.parent.mkdir()
    path.write_bytes(b"original owner image")
    qm.db.update_frame(job["id"], 1, status="DONE", output_file=str(path))
    assert qm.db.reset_frame_if_done(job["id"], 1, status="PENDING", output_file=None)
    before = qm.db.get_frame(job["id"], 1)
    events = []
    qm.bus.subscribe(events.append)
    data = b"old worker image"
    result = delivery.owner_receive_frame(qm, job["id"], 1,
                                          hashlib.sha256(data).hexdigest(), "worker", data)
    assert result == {"ok": True, "stale": True, "duplicate": True}
    assert path.read_bytes() == b"original owner image"
    assert qm.db.get_frame(job["id"], 1) == before
    assert events == []


def test_current_generation_delivery_accepted_and_duplicate_preserves_metadata(qm, tmp_path):
    job = _owned_job(qm, tmp_path)
    qm.db.update_frame(job["id"], 2, status="DONE")
    qm.db.reset_frame_if_done(job["id"], 2, status="PENDING", output_file=None)
    events = []
    qm.bus.subscribe(events.append)
    data = b"current generation image"
    result = delivery.owner_receive_frame(qm, job["id"], 2,
                                          hashlib.sha256(data).hexdigest(), "worker-a", data,
                                          generation=1)
    assert result == {"ok": True}
    before = qm.db.get_frame(job["id"], 2)
    assert before["generation"] == 1 and before["node_id"] == "worker-a"
    frame_event = next(e for e in events if e["type"] == "frame_repl")
    assert frame_event["fields"]["generation"] == 1
    other = b"different image"
    result = delivery.owner_receive_frame(qm, job["id"], 2,
                                          hashlib.sha256(other).hexdigest(), "worker-b", other,
                                          generation=1)
    assert result == {"ok": True, "duplicate": True}
    assert qm.db.get_frame(job["id"], 2) == before
    assert Path(before["output_file"]).read_bytes() == data


def test_future_generation_delivery_cannot_advance_owner(qm, tmp_path):
    job = _owned_job(qm, tmp_path)
    data = b"future image"
    result = delivery.owner_receive_frame(qm, job["id"], 1,
                                          hashlib.sha256(data).hexdigest(), "worker", data,
                                          generation=1)
    assert result["ok"] is False
    assert qm.db.get_frame(job["id"], 1)["generation"] == 0
    assert not (tmp_path / "out" / "frame_0001.png").exists()


def test_delivery_and_reset_are_serialized(qm, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    job = _owned_job(qm, tmp_path)
    at_replace, allow_replace, reset_started = Event(), Event(), Event()
    original_replace = Path.replace

    def blocked_replace(path, target):
        at_replace.set()
        assert allow_replace.wait(3)
        return original_replace(path, target)

    monkeypatch.setattr(Path, "replace", blocked_replace)
    data = b"valid image"

    def reset():
        reset_started.set()
        return qm.db.reset_frame_if_done(job["id"], 1, status="PENDING", output_file=None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        receive = pool.submit(delivery.owner_receive_frame, qm, job["id"], 1,
                              hashlib.sha256(data).hexdigest(), "worker", data)
        try:
            assert at_replace.wait(3)
            resetting = pool.submit(reset)
            assert reset_started.wait(3)
            assert not resetting.done()
        finally:
            allow_replace.set()
        assert receive.result(timeout=3)["ok"]
        assert resetting.result(timeout=3)
    row = qm.db.get_frame(job["id"], 1)
    assert row["status"] == "PENDING" and row["generation"] == 1


def test_owner_receive_frame_reports_disabled(tmp_path):
    from rman.net.delivery import owner_receive_frame
    import hashlib
    db = Database(tmp_path / "o.sqlite3", node_id="A")
    job = db.create_job(str(tmp_path / "s.blend"), "Scene", 1, 1,
                        output_override=str(tmp_path / "out" / "f_####"))
    db.update_job(job["id"], owner_id="A", enabled=0, file_format="PNG")
    class QM:
        def __init__(s): s.db=db; s.node_id="A"; s.data_dir=tmp_path
        def owner_completion_check(s, j, note=None): pass
        def _emit_job(s, j): pass
        # B6: фейк QM симулирует интерфейс QueueManager — owner_receive_frame
        # теперь зовёт effective_output, поэтому фейку нужен тот же метод
        def effective_output(s, job_row):
            return job_row.get("output_resolved") or job_row.get("output_override")
        bus = type("B", (), {"emit": lambda *a: None})()
    data = b"x"
    res = owner_receive_frame(QM(), job["id"], 1,
                              hashlib.sha256(data).hexdigest(), "B", data)
    assert res["ok"] is True and res.get("job_disabled") is True


def test_delivery_drops_job_on_disabled_response(tmp_path):
    from rman.net.delivery import DeliveryQueue
    dropped = []
    dq = DeliveryQueue(db=None, data_dir=tmp_path, node_id="B",
                       on_drop=lambda jid: dropped.append(jid))
    class Resp:
        status_code = 200
        def json(self): return {"ok": True, "job_disabled": True}
    dq.http = type("H", (), {"post": lambda self, *a, **k: Resp()})()
    f = tmp_path / "f.png"; f.write_bytes(b"x")
    dq.add("J", 1, f, {"address": "127.0.0.1", "api_port": 8720})
    dq.pump()
    assert dropped == ["J"]
    assert dq.pending_count("J") == 0


def test_delivery_drops_job_on_404(tmp_path):
    # 404 от владельца => _deliver -> "drop"; pump снимает ВСЕ записи задачи
    # (несколько кадров) и один раз зовёт on_drop(job_id)
    db = Database(tmp_path / "d404.sqlite3")
    dropped = []
    http = FakeHttp("notfound")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http,
                                on_drop=lambda jid: dropped.append(jid))
    p1 = _make_frame_file(tmp_path, "0001.png")
    p2 = _make_frame_file(tmp_path, "0002.png")
    dq.add("job1", 1, p1, OWNER)
    dq.add("job1", 2, p2, OWNER)
    assert dq._deliver({"job_id": "job1", "frame": 1, "path": p1,
                        "owner": OWNER}) == "drop"

    delivered = dq.pump()
    assert delivered == 0
    assert dropped == ["job1"]  # ровно один вызов, дедуп в одном проходе
    assert dq.pending_count("job1") == 0


# --- delivery.DeliveryQueue ---

class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class FakeHttp:
    def __init__(self, outcome="ok"):
        self.outcome = outcome  # "ok" | "duplicate" | "error" | "raise"
        self.calls = []

    def post(self, url, content=None, timeout=None):
        self.calls.append((url, content))
        if self.outcome == "raise":
            raise ConnectionError("simulated network failure")
        if self.outcome == "error":
            return FakeResponse(500, {"ok": False})
        if self.outcome == "notfound":
            # .json() не должен вызываться на 404-пути — вернём объект, чей
            # json() бросит, чтобы поймать нарушение контракта
            return FakeResponse(404, None)
        if self.outcome == "duplicate":
            return FakeResponse(200, {"ok": True, "duplicate": True})
        if self.outcome == "stale":
            return FakeResponse(200, {"ok": True, "duplicate": True, "stale": True})
        return FakeResponse(200, {"ok": True})


OWNER = {"node_id": "owner-node", "address": "127.0.0.1", "api_port": 8720}


def _make_frame_file(tmp_path, name="0001.png", content=b"frame bytes"):
    p = tmp_path / name
    p.write_bytes(content)
    return p


def test_delivery_queue_pump_ok_removes_file_and_entry(tmp_path):
    db = Database(tmp_path / "d.sqlite3")
    path = _make_frame_file(tmp_path)
    http = FakeHttp("ok")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http)
    dq.add("job1", 1, path, OWNER)
    assert dq.pending_count() == 1

    delivered = dq.pump()
    assert delivered == 1
    assert dq.pending_count() == 0
    assert not path.exists()
    assert len(http.calls) == 1
    assert "sha256=" in http.calls[0][0]
    assert "node_id=worker-node" in http.calls[0][0]


def test_delivery_queue_pump_error_keeps_entry_and_file(tmp_path):
    db = Database(tmp_path / "d2.sqlite3")
    path = _make_frame_file(tmp_path)
    http = FakeHttp("error")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http)
    dq.add("job1", 1, path, OWNER)

    delivered = dq.pump()
    assert delivered == 0
    assert dq.pending_count() == 1
    assert path.exists()


def test_delivery_queue_pump_exception_keeps_entry(tmp_path):
    db = Database(tmp_path / "d3.sqlite3")
    path = _make_frame_file(tmp_path)
    http = FakeHttp("raise")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http)
    dq.add("job1", 1, path, OWNER)

    delivered = dq.pump()
    assert delivered == 0
    assert dq.pending_count() == 1
    assert path.exists()


def test_delivery_queue_pump_duplicate_removes_file_and_entry(tmp_path):
    db = Database(tmp_path / "d4.sqlite3")
    path = _make_frame_file(tmp_path)
    http = FakeHttp("duplicate")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http)
    dq.add("job1", 1, path, OWNER)

    delivered = dq.pump()
    assert delivered == 1
    assert dq.pending_count() == 0
    assert not path.exists()


def test_delivery_posts_thumb_after_frame_delivered(tmp_path):
    # миниатюра лежит в previews/ рабочей папки воркера (tmp_path == dq.data_dir)
    # — после успешной доставки кадра она должна уйти владельцу отдельным POST
    db = Database(tmp_path / "dthumb_ok.sqlite3")
    path = _make_frame_file(tmp_path)
    previews = tmp_path / "previews"
    previews.mkdir()
    (previews / "job1_1.jpg").write_bytes(b"\xff\xd8\xff")

    http = FakeHttp("ok")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http)
    dq.add("job1", 1, path, OWNER)

    delivered = dq.pump()
    assert delivered == 1
    thumb_calls = [c for c in http.calls if "/api/net/thumb/" in c[0]]
    assert len(thumb_calls) == 1
    assert "/api/net/thumb/job1/1" in thumb_calls[0][0]
    assert thumb_calls[0][1] == b"\xff\xd8\xff"


def test_delivery_no_thumb_call_when_thumb_file_missing(tmp_path):
    # нет миниатюры на диске воркера (не EXR/не Task 6 путь) — POST на /thumb
    # вообще не отправляется, доставка кадра при этом не страдает
    db = Database(tmp_path / "dthumb_missing.sqlite3")
    path = _make_frame_file(tmp_path)
    http = FakeHttp("ok")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http)
    dq.add("job1", 1, path, OWNER)

    delivered = dq.pump()
    assert delivered == 1
    assert not any("/api/net/thumb/" in c[0] for c in http.calls)


class ThumbFailsHttp:
    """Кадр (POST /api/net/frame/...) доставляется успешно, а любой POST на
    /api/net/thumb/ падает — имитирует best-effort отказ доставки миниатюры."""

    def __init__(self):
        self.calls = []

    def post(self, url, content=None, timeout=None):
        self.calls.append((url, content))
        if "/api/net/thumb/" in url:
            raise ConnectionError("simulated thumb delivery failure")
        return FakeResponse(200, {"ok": True})


def test_thumb_post_failure_does_not_break_frame_delivery(tmp_path):
    """Миниатюра — best-effort: её отказ не переводит кадр в retry."""
    db = Database(tmp_path / "dthumb_fail.sqlite3")
    path = _make_frame_file(tmp_path)
    previews = tmp_path / "previews"
    previews.mkdir()
    (previews / "job1_1.jpg").write_bytes(b"\xff\xd8\xff")

    http = ThumbFailsHttp()
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http)
    dq.add("job1", 1, path, OWNER)

    delivered = dq.pump()
    # кадр доставлен и снят из очереди несмотря на упавшую доставку миниатюры
    assert delivered == 1
    assert dq.pending_count() == 0
    assert not path.exists()
    assert any("/api/net/thumb/" in c[0] for c in http.calls)


def test_delivery_queue_pending_count_per_job(tmp_path):
    db = Database(tmp_path / "d5.sqlite3")
    p1 = _make_frame_file(tmp_path, "0001.png")
    p2 = _make_frame_file(tmp_path, "0002.png")
    p3 = _make_frame_file(tmp_path, "0003.png")
    http = FakeHttp("error")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=http)
    dq.add("job1", 1, p1, OWNER)
    dq.add("job1", 2, p2, OWNER)
    dq.add("job2", 3, p3, OWNER)

    assert dq.pending_count() == 3
    assert dq.pending_count("job1") == 2
    assert dq.pending_count("job2") == 1
    assert dq.pending_count("job-none") == 0


def test_delivery_queue_rescan_restores_after_restart(tmp_path):
    db = Database(tmp_path / "d6.sqlite3")
    p1 = _make_frame_file(tmp_path, "0001.png")
    p2 = _make_frame_file(tmp_path, "0002.png")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node")
    assert dq.pending_count() == 0

    dq.rescan([
        {"job_id": "job1", "frame": 1, "path": p1, "owner": OWNER},
        {"job_id": "job1", "frame": 2, "path": p2, "owner": OWNER},
    ])
    assert dq.pending_count() == 2
    assert dq.pending_count("job1") == 2

    http = FakeHttp("ok")
    dq.http = http
    delivered = dq.pump()
    assert delivered == 2
    assert dq.pending_count() == 0
    assert not p1.exists() and not p2.exists()


def test_delivery_queue_captures_generation_and_rescan_uses_persisted_row(tmp_path):
    db = Database(tmp_path / "generation.sqlite3")
    job = db.create_job("x.blend", "S", 1, 2)
    db.update_frame(job["id"], 1, generation=1)
    db.update_frame(job["id"], 2, generation=2)
    http = FakeHttp("ok")
    queue = delivery.DeliveryQueue(db, tmp_path, "worker", http=http)
    first = _make_frame_file(tmp_path, "first.png")
    second = _make_frame_file(tmp_path, "second.png")
    queue.add(job["id"], 1, first, OWNER)
    db.update_frame(job["id"], 1, generation=3)
    queue.rescan([{"job_id": job["id"], "frame": 2, "path": second, "owner": OWNER}])
    assert queue.pump() == 2
    assert "generation=1" in http.calls[0][0]
    assert "generation=2" in http.calls[1][0]
    assert first.exists()  # старое подтверждение не удаляет файл нового поколения
    assert not second.exists()


def test_stale_delivery_queue_ack_does_not_send_preview(tmp_path):
    db = Database(tmp_path / "stale.sqlite3")
    http = FakeHttp("stale")
    queue = delivery.DeliveryQueue(db, tmp_path, "worker", http=http)
    previews = tmp_path / "previews"
    previews.mkdir()
    (previews / "job1_1.jpg").write_bytes(b"old preview")
    frame = _make_frame_file(tmp_path)
    queue.add("job1", 1, frame, OWNER, generation=2)
    assert queue.pump() == 1
    assert queue.pending_count() == 0
    assert len(http.calls) == 1
    assert "generation=2" in http.calls[0][0]


def test_delivery_queue_start_stop_smoke(tmp_path):
    db = Database(tmp_path / "d7.sqlite3")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=FakeHttp("ok"))
    dq.start()
    dq.start()  # idempotent, no second thread
    dq.stop()


# --- job_out frames_awaiting_delivery ---

def test_job_out_frames_awaiting_delivery_zero_without_delivery(qm, tmp_path):
    job = _owned_job(qm, tmp_path)
    out = qm.job_out(job["id"])
    assert out["frames_awaiting_delivery"] == 0


def test_job_out_frames_awaiting_delivery_from_queue(qm, tmp_path):
    job = _owned_job(qm, tmp_path)
    db = Database(tmp_path / "wq.sqlite3")
    dq = delivery.DeliveryQueue(db, tmp_path, "worker-node", http=FakeHttp("error"))
    dq.add(job["id"], 1, _make_frame_file(tmp_path), OWNER)
    dq.add(job["id"], 2, _make_frame_file(tmp_path, "0002.png"), OWNER)
    qm.delivery = dq
    out = qm.job_out(job["id"])
    assert out["frames_awaiting_delivery"] == 2
