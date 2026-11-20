import time

from rman.db import Database
from rman.net.claims import ClaimsRuntime
from rman.net.service import NetworkService
from rman.net.transport import InMemoryHub
from rman.queue_manager import QueueManager


def make_node(tmp_path, hub, nid, with_claims=False):
    db = Database(tmp_path / f"{nid}.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path / nid,
                      resolve_blender=lambda b: "bl", node_id=nid)
    claims = ClaimsRuntime(db, nid, qm.bus) if with_claims else None
    if claims is not None:
        qm.claims = claims
    svc = NetworkService(db, qm, nid, claims=claims)
    transport = hub.register(nid, svc.handle_remote_event, svc.local_snapshot)
    svc.transport = transport
    svc.attach()
    return db, qm, svc


def test_job_created_on_a_appears_on_b(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 2)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])          # локальная мутация → рассылка
    got = db_b.get_job(job["id"])
    assert got is not None and got["owner_id"] == "aaa"


def test_edit_replicates_and_echo_suppressed(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 2)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])
    qm_b.edit_job(job["id"], {"frame_end": 9})   # правка ЧУЖОЙ задачи с b
    assert db_a.get_job(job["id"])["frame_end"] == 9  # долетело до a
    assert db_b.get_job(job["id"])["frame_end"] == 9


def test_delete_replicates_as_tombstone(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 2)
    qm_a._emit_job(job["id"])
    qm_a.delete_job(job["id"])
    assert db_b.get_job(job["id"]) is None
    assert db_b.is_tombstoned(job["id"])


def test_late_joiner_syncs_snapshot(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, svc_a = make_node(tmp_path, hub, "aaa")
    job = db_a.create_job("x.blend", "S", 1, 2)
    qm_a._emit_job(job["id"])
    db_c, qm_c, svc_c = make_node(tmp_path, hub, "ccc")
    assert db_c.get_job(job["id"]) is None      # пропустил событие
    changed = svc_c.sync_with({"node_id": "aaa"})
    assert changed >= 1
    assert db_c.get_job(job["id"]) is not None


def test_remote_scene_edit_resets_frames_deterministically(tmp_path):
    # критический фикс #1: правка сцены/диапазона, применённая с чужого узла,
    # должна сбросить кадры так же, как edit_job делает это локально —
    # иначе владелец и реплика расходятся (у владельца кадры пересозданы
    # 1..9 PENDING, у реплики остался старый прогресс 1..3 с DONE-кадром)
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 3)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])                     # реплицировалось на b
    db_a.update_frame(job["id"], 1, status="DONE", output_file="C:/o/1.png")

    qm_b.edit_job(job["id"], {"frame_end": 9})     # правка ЧУЖОЙ задачи с b

    a_job = db_a.get_job(job["id"])
    assert a_job["status"] == "QUEUED"             # не мгновенно DONE
    a_frames = db_a.frames(job["id"])
    assert [f["frame"] for f in a_frames] == list(range(1, 10))
    assert all(f["status"] == "PENDING" for f in a_frames)


def test_remote_sort_order_only_edit_does_not_reset_frames(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 3)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])
    db_a.update_frame(job["id"], 1, status="DONE", output_file="C:/o/1.png")

    qm_b.edit_job(job["id"], {"sort_order": -1})   # правка, не задевающая кадры

    frames = db_a.frames(job["id"])
    assert [f["frame"] for f in frames] == [1, 2, 3]
    assert frames[0]["status"] == "DONE"           # прогресс не сброшен


def test_frame_repl_event_broadcasts_and_applies_remotely(tmp_path):
    # важный фикс #3: живая репликация кадров рендера, не только снапшот
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 3)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])                      # реплицировалось на b

    qm_a.bus.emit({"type": "frame_repl", "job_id": job["id"], "frame": 1,
                   "fields": {"status": "DONE", "output_file": "C:/o/1.png",
                              "node_id": "aaa"}})

    f = [f for f in db_b.frames(job["id"]) if f["frame"] == 1][0]
    assert f["status"] == "DONE" and f["node_id"] == "aaa"


def test_next_job_skips_foreign_jobs(tmp_path):
    hub = InMemoryHub()
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb")
    foreign = db_b.create_job("y.blend", "S", 1, 2)
    db_b.update_job(foreign["id"], _from_network=True, owner_id="zzz")
    own = db_b.create_job("x.blend", "S", 1, 2)
    db_b.update_job(own["id"], _from_network=True, owner_id="bbb")
    qm_b._running = True
    assert qm_b._next_job()["id"] == own["id"]


def test_remote_delete_kills_local_active_render(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb")
    job = db_b.create_job("x.blend", "S", 1, 5)
    db_b.update_job(job["id"], _from_network=True, owner_id="bbb")
    qm_b._emit_job(job["id"])                # реплицировалось на a

    class StubRunner:
        killed = False
        def kill(self): self.killed = True

    runner = StubRunner()
    qm_b._active_job_id = job["id"]
    qm_b._active_runner = runner

    qm_a.delete_job(job["id"])               # удаление с ЧУЖОГО узла

    assert runner.killed, "активный рендер удалённой задачи должен быть убит"
    assert qm_b._cancel_requested is True
    assert db_b.get_job(job["id"]) is None


def test_snapshot_merge_resets_frames_on_range_change(tmp_path):
    # Critical-adjacent #1: диапазон поменялся И в том же снапшоте пришёл
    # прогресс (кадр 1 уже DONE) — лечение снапшотом не должно затирать
    # co-delivered прогресс сбросом кадров в PENDING (см. merge_snapshot →
    # replace_frames → повторное применение snap["frames"])
    hub = InMemoryHub()
    db_a, qm_a, svc_a = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, svc_b = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 3)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])                      # реплицировалось на b
    hub.partition("bbb", offline=True)             # b «отвалился»
    qm_a.edit_job(job["id"], {"frame_end": 9})     # диапазон изменился без b
    db_a.update_frame(job["id"], 1, status="DONE", output_file="C:/o/1.png")
    hub.partition("bbb", offline=False)
    changed = svc_b.sync_with({"node_id": "aaa"})  # лечимся снапшотом
    assert changed >= 1
    frames_b = db_b.frames(job["id"])
    assert [f["frame"] for f in frames_b] == list(range(1, 10))
    assert frames_b[0]["status"] == "DONE"          # co-delivered прогресс сохранён
    assert all(f["status"] == "PENDING" for f in frames_b[1:])


def test_snapshot_merge_emits_deletion_to_ui(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, svc_a = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, svc_b = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 2)
    qm_a._emit_job(job["id"])
    hub.partition("bbb", offline=True)
    qm_a.delete_job(job["id"])
    hub.partition("bbb", offline=False)
    seen = []
    qm_b.bus.subscribe(lambda e: seen.append(e) if e.get("type") == "job_deleted" else None)
    svc_b.sync_with({"node_id": "aaa"})
    assert any(e.get("job_id") == job["id"] for e in seen)


def test_snapshot_heal_stops_orphaned_render(tmp_path):
    # если задачу удалили на a, пока b был офлайн и активно «рендерил» её —
    # лечение снапшотом должно остановить рендер так же, как это делает
    # живое удалённое удаление (_echo_to_ui), иначе b продолжит рендерить
    # то, чего уже ни у кого нет
    hub = InMemoryHub()
    db_a, qm_a, svc_a = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, svc_b = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 5)
    qm_a._emit_job(job["id"])                       # реплицировалось на b

    class StubRunner:
        killed = False
        def kill(self): self.killed = True

    runner = StubRunner()
    qm_b._active_job_id = job["id"]
    qm_b._active_runner = runner

    hub.partition("bbb", offline=True)              # b «отвалился», рендерит дальше
    qm_a.delete_job(job["id"])                       # удалили с a, b не увидел живьём
    hub.partition("bbb", offline=False)

    svc_b.sync_with({"node_id": "aaa"})              # лечимся снапшотом

    assert runner.killed, "активный рендер удалённой задачи должен быть убит"
    assert qm_b._cancel_requested is True
    assert db_b.get_job(job["id"]) is None


def test_snapshot_merge_resets_frames_on_range_shrink(tmp_path):
    # сжатие диапазона (не только расширение) — b хранит кадры вне нового
    # диапазона (включая «прогресс» DONE), которых уже нет в снапшоте a;
    # без явного replace_frames по диффу диапазона они бы тихо остались
    hub = InMemoryHub()
    db_a, qm_a, svc_a = make_node(tmp_path, hub, "aaa")
    db_b, qm_b, svc_b = make_node(tmp_path, hub, "bbb")
    job = db_a.create_job("x.blend", "S", 1, 9)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])                       # реплицировалось на b (только job-строка)
    # b узнал про кадры отдельно (например, из живого рендера) — включая
    # прогресс за пределами будущего сжатого диапазона
    db_b.replace_frames(job["id"], 1, 9)
    db_b.update_frame(job["id"], 9, status="DONE", output_file="C:/o/9.png")

    hub.partition("bbb", offline=True)              # b «отвалился»
    qm_a.edit_job(job["id"], {"frame_end": 3})      # диапазон сжался без b
    hub.partition("bbb", offline=False)

    changed = svc_b.sync_with({"node_id": "aaa"})   # лечимся снапшотом
    assert changed >= 1
    frames_b = db_b.frames(job["id"])
    assert [f["frame"] for f in frames_b] == [1, 2, 3]       # 4..9 (включая DONE) убраны
    assert all(f["status"] != "DONE" for f in frames_b)


def test_hub_delivers_to_others_and_respects_partition():
    hub = InMemoryHub()
    seen_a, seen_b = [], []
    ta = hub.register("a", seen_a.append, lambda: {"from": "a"})
    tb = hub.register("b", seen_b.append, lambda: {"from": "b"})
    ta.broadcast({"x": 1})
    assert seen_b == [{"x": 1}] and seen_a == []
    assert tb.fetch_snapshot({"node_id": "a"}) == {"from": "a"}
    hub.partition("b", offline=True)
    ta.broadcast({"x": 2})
    assert seen_b == [{"x": 1}]
    assert ta.fetch_snapshot({"node_id": "b"}) is None
    hub.partition("b", offline=False)
    ta.broadcast({"x": 3})
    assert seen_b == [{"x": 1}, {"x": 3}]


def test_claim_repl_broadcasts_and_applies_on_remote_node(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, svc_a = make_node(tmp_path, hub, "aaa", with_claims=True)
    db_b, qm_b, svc_b = make_node(tmp_path, hub, "bbb", with_claims=True)
    job = db_a.create_job("x.blend", "S", 1, 5)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])                       # реплицировалось на b

    qm_a.claims.local_claim(job["id"], 3)            # локальный клейм на a

    rows = db_b.claims(job["id"])
    assert len(rows) == 1
    assert rows[0]["frame"] == 3 and rows[0]["node_id"] == "aaa"


def test_claim_repl_notifies_registered_active_render_ahead(tmp_path):
    # b держит активный рендер той же задачи и уже прошёл кадр 1; чужой
    # клейм на кадр 4 (впереди b) должен дойти до ClaimsRuntime.on_remote_claim
    # и вызвать writer — плейсхолдер, чтобы b пропустил занятый кадр
    hub = InMemoryHub()
    db_a, qm_a, svc_a = make_node(tmp_path, hub, "aaa", with_claims=True)
    db_b, qm_b, svc_b = make_node(tmp_path, hub, "bbb", with_claims=True)
    job = db_a.create_job("x.blend", "S", 1, 5)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])                       # реплицировалось на b

    written = []
    qm_b.claims.register_render(job["id"], writer=written.append,
                                current_frame_provider=lambda: 1)

    qm_a.claims.local_claim(job["id"], 4)            # a обгоняет b

    assert written == [4]


class FakeRunner:
    def __init__(self): self.killed = False
    def kill(self): self.killed = True


def test_remote_disable_stops_active_render(tmp_path):
    from rman.net.service import NetworkService
    from rman.net import replication
    db = Database(tmp_path / "s.sqlite3", node_id="B")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    db.update_job(job["id"], owner_id="A")

    class QM:
        def __init__(self):
            self.db = db; self.node_id = "B"
            self._active_job_id = job["id"]; self._active_runner = FakeRunner()
            self._cancel_requested = False
            self.bus = type("B", (), {"subscribe": lambda *a: None,
                                      "emit": lambda *a: None})()
        def _emit_job(self, jid): pass
        def _clear_previews(self, jid): pass
    qm = QM()
    svc = NetworkService(db, qm, "B", transport=None)
    # владелец A выключил «выполнять» → прилетает job_upsert с enabled=0
    db.update_job(job["id"], enabled=0)  # bump rev локально для payload
    ev = replication.job_event(db.get_job(job["id"]))
    # откат до применения: и enabled, и rev — иначе apply_event видит тот же
    # (rev, rev_origin), что уже "применён" локально, и не применяет событие
    # повторно (идемпотентность в replication._apply_job_upsert)
    db.update_job(job["id"], enabled=1, rev=1, _from_network=True)
    svc.handle_remote_event(ev)
    assert qm._active_runner.killed is True


def test_offline_suppresses_broadcast(tmp_path):
    from rman.net.service import NetworkService
    sent = []
    class T:
        def broadcast(self, ev): sent.append(ev)
    db = Database(tmp_path / "s.sqlite3", node_id="A")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    class QM:
        def __init__(self): self.db = db; self.node_id="A"; self._active_job_id=None
        bus = type("B", (), {"subscribe": lambda *a: None})()
    svc = NetworkService(db, QM(), "A", transport=T(), online=lambda: False)
    svc._on_local_event({"type": "job_update", "job": {"id": job["id"]}})
    assert sent == []  # офлайн — не бродкастим


def test_partitioned_node_cannot_send_or_fetch():
    hub = InMemoryHub()
    seen_a, seen_b = [], []
    ta = hub.register("a", seen_a.append, lambda: {"from": "a"})
    tb = hub.register("b", seen_b.append, lambda: {"from": "b"})
    hub.partition("b", offline=True)
    tb.broadcast({"x": 1})                      # отрезанный узел не вещает
    assert seen_a == []
    assert tb.fetch_snapshot({"node_id": "a"}) is None  # и не качает
    hub.partition("b", offline=False)
    tb.broadcast({"x": 2})
    assert seen_a == [{"x": 2}]


def test_live_owner_done_frames_reach_running_worker_files(tmp_path):
    # Воспроизводит проблему: Blender уже запущен, а готовые кадры владельца
    # приходят позже. Одного обновления БД и UI недостаточно для skip-existing.
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa", with_claims=True)
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb", with_claims=True)
    job = db_a.create_job("x.blend", "S", 1, 6)
    db_a.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm_a._emit_job(job["id"])
    out = tmp_path / "worker-output"
    out.mkdir()
    current_file = out / "0002.png"
    current_file.write_bytes(b"Blender is rendering this frame")
    qm_b.claims.register_render(
        job["id"], lambda f: (out / f"{f:04d}.png").touch(exist_ok=True),
        lambda: 2,
        lambda f: (out / f"{f:04d}.png").unlink(missing_ok=True))

    for frame in (1, 2, 4, 6):
        db_a.update_frame(job["id"], frame, status="DONE", node_id="aaa")
        qm_a.bus.emit({"type": "frame_repl", "job_id": job["id"],
                       "frame": frame, "fields": {"status": "DONE", "node_id": "aaa"}})

    assert {f["frame"] for f in db_b.frames(job["id"]) if f["status"] == "DONE"} == {1, 2, 4, 6}
    assert {p.name for p in out.iterdir()} == {"0002.png", "0004.png", "0006.png"}
    assert current_file.read_bytes() == b"Blender is rendering this frame"
    assert (out / "0004.png").stat().st_size == 0
    assert (out / "0006.png").stat().st_size == 0


def test_remote_reset_generation_releases_future_done_placeholder(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa", with_claims=True)
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb", with_claims=True)
    job = db_a.create_job("x.blend", "S", 1, 5)
    qm_a._emit_job(job["id"])
    placeholders = set()
    qm_b.claims.register_render(job["id"], placeholders.add, lambda: 1,
                                placeholders.discard)
    db_a.update_frame(job["id"], 4, status="DONE")
    qm_a.bus.emit({"type": "frame_repl", "job_id": job["id"], "frame": 4,
                   "fields": {"status": "DONE"}})
    assert placeholders == {4}

    assert db_a.reset_frame_if_done(job["id"], 4, status="PENDING", output_file=None)
    # Вызывающая сторона передаёт статус; поколение сервис берёт из БД.
    qm_a.bus.emit({"type": "frame_repl", "job_id": job["id"], "frame": 4,
                   "fields": {"status": "PENDING", "output_file": None}})

    assert db_b.get_frame(job["id"], 4)["generation"] == 1
    assert db_b.get_frame(job["id"], 4)["status"] == "PENDING"
    assert placeholders == set()


def test_snapshot_done_and_claim_reconcile_active_worker(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa", with_claims=True)
    db_b, qm_b, svc_b = make_node(tmp_path, hub, "bbb", with_claims=True)
    job = db_a.create_job("x.blend", "S", 1, 6)
    qm_a._emit_job(job["id"])
    placeholders = set()
    qm_b.claims.register_render(job["id"], placeholders.add, lambda: 1,
                                placeholders.discard)
    hub.partition("bbb", offline=True)
    db_a.update_frame(job["id"], 3, status="DONE")
    qm_a.claims.local_claim(job["id"], 5)
    assert placeholders == set()
    hub.partition("bbb", offline=False)

    assert svc_b.sync_with({"node_id": "aaa"}) > 0

    assert db_b.get_frame(job["id"], 3)["status"] == "DONE"
    assert db_b.claims(job["id"])[0]["frame"] == 5
    assert placeholders == {3, 5}


def test_snapshot_reconcile_uses_merged_done_not_stale_pending(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa", with_claims=True)
    db_b, qm_b, svc_b = make_node(tmp_path, hub, "bbb", with_claims=True)
    job = db_a.create_job("x.blend", "S", 1, 5)
    qm_a._emit_job(job["id"])
    db_b.update_frame(job["id"], 4, status="DONE")
    placeholders = {4}
    qm_b.claims.register_render(job["id"], placeholders.add, lambda: 1,
                                placeholders.discard)

    svc_b.sync_with({"node_id": "aaa"})

    assert db_b.get_frame(job["id"], 4)["status"] == "DONE"
    assert placeholders == {4}


def test_live_reset_keeps_placeholder_for_still_claimed_frame(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa", with_claims=True)
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb", with_claims=True)
    job = db_a.create_job("x.blend", "S", 1, 5)
    qm_a._emit_job(job["id"])
    placeholders = set()
    qm_b.claims.register_render(job["id"], placeholders.add, lambda: 1,
                                placeholders.discard)
    qm_a.claims.local_claim(job["id"], 4)
    db_a.update_frame(job["id"], 4, status="DONE")
    qm_a.bus.emit({"type": "frame_repl", "job_id": job["id"], "frame": 4,
                   "fields": {"status": "DONE"}})
    assert db_a.reset_frame_if_done(job["id"], 4, status="PENDING")

    qm_a.bus.emit({"type": "frame_repl", "job_id": job["id"], "frame": 4,
                   "fields": {"status": "PENDING"}})

    assert db_b.get_frame(job["id"], 4)["status"] == "PENDING"
    assert placeholders == {4}


def test_live_done_at_current_frame_does_not_touch_renderer_file(tmp_path):
    hub = InMemoryHub()
    db_a, qm_a, _ = make_node(tmp_path, hub, "aaa", with_claims=True)
    db_b, qm_b, _ = make_node(tmp_path, hub, "bbb", with_claims=True)
    job = db_a.create_job("x.blend", "S", 1, 5)
    qm_a._emit_job(job["id"])
    written, removed = [], []
    qm_b.claims.register_render(job["id"], written.append, lambda: 4,
                                removed.append)

    qm_a.bus.emit({"type": "frame_repl", "job_id": job["id"], "frame": 4,
                   "fields": {"status": "DONE", "finished_at": time.time()}})

    assert db_b.get_frame(job["id"], 4)["status"] == "DONE"
    assert written == []
    assert 4 not in removed
