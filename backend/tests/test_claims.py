import time

from rman.db import Database
from rman.net.claims import ClaimsRuntime


def make_runtime(tmp_path, node_id="aaa", ttl_s=60, sweep_interval=5.0):
    db = Database(tmp_path / f"{node_id}.sqlite3")
    bus_events: list = []
    bus = type("Bus", (), {"emit": lambda self, e: bus_events.append(e)})()
    rt = ClaimsRuntime(db, node_id, bus, ttl_s=ttl_s, sweep_interval=sweep_interval)
    return db, bus_events, rt


def test_local_claim_writes_row_and_emits_claim_repl(tmp_path):
    db, events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 5)
    rt.local_claim(job["id"], 3)

    rows = db.claims(job["id"])
    assert len(rows) == 1
    assert rows[0]["frame"] == 3 and rows[0]["node_id"] == "aaa"

    assert len(events) == 1
    evt = events[0]
    assert evt["type"] == "claim_repl"
    assert evt["job_id"] == job["id"] and evt["frame"] == 3
    assert evt["node_id"] == "aaa"
    assert isinstance(evt["claimed_at"], float)


def test_on_remote_claim_ahead_of_current_calls_writer(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    written = []
    rt.register_render(job["id"], writer=written.append,
                       current_frame_provider=lambda: 3)

    rt.on_remote_claim({"job_id": job["id"], "frame": 7,
                        "node_id": "bbb", "claimed_at": time.time()})

    assert written == [7]


def test_on_remote_claim_behind_current_is_ignored(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    written = []
    rt.register_render(job["id"], writer=written.append,
                       current_frame_provider=lambda: 7)

    rt.on_remote_claim({"job_id": job["id"], "frame": 3,
                        "node_id": "bbb", "claimed_at": time.time()})

    assert written == []


def test_on_remote_claim_equal_current_is_ignored(tmp_path):
    # спека: конфликт («оба начали») — проигравший не убивает кадр
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    written = []
    rt.register_render(job["id"], writer=written.append,
                       current_frame_provider=lambda: 5)

    rt.on_remote_claim({"job_id": job["id"], "frame": 5,
                        "node_id": "bbb", "claimed_at": time.time()})

    assert written == []


def test_on_remote_claim_no_current_frame_treated_as_ahead(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    written = []
    rt.register_render(job["id"], writer=written.append,
                       current_frame_provider=lambda: None)

    rt.on_remote_claim({"job_id": job["id"], "frame": 1,
                        "node_id": "bbb", "claimed_at": time.time()})

    assert written == [1]


def test_on_remote_claim_without_active_render_is_noop(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    # ничего не зарегистрировано
    rt.on_remote_claim({"job_id": job["id"], "frame": 1,
                        "node_id": "bbb", "claimed_at": time.time()})
    # не падает; writer не задан вовсе


def test_on_remote_claim_for_other_job_is_ignored(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    other = db.create_job("y.blend", "S", 1, 10)
    written = []
    rt.register_render(job["id"], writer=written.append,
                       current_frame_provider=lambda: 1)

    rt.on_remote_claim({"job_id": other["id"], "frame": 5,
                        "node_id": "bbb", "claimed_at": time.time()})

    assert written == []


def test_unregister_render_clears_writer(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    written = []
    rt.register_render(job["id"], writer=written.append,
                       current_frame_provider=lambda: 1)
    rt.unregister_render()

    rt.on_remote_claim({"job_id": job["id"], "frame": 5,
                        "node_id": "bbb", "claimed_at": time.time()})
    assert written == []


def test_sweep_drops_dead_node_claims_and_returns_released(tmp_path):
    db, _events, rt = make_runtime(tmp_path, ttl_s=60)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_peer("bbb", "B", "1.2.3.4", 8720, now - 120, "{}")  # протух
    db.upsert_peer("ccc", "C", "1.2.3.5", 8720, now, "{}")        # жив
    db.upsert_claim(job["id"], 1, "bbb", now - 120)
    db.upsert_claim(job["id"], 2, "ccc", now)

    released = rt.sweep(now)

    assert released == [(job["id"], 1)]
    remaining = {c["frame"]: c["node_id"] for c in db.claims(job["id"])}
    assert remaining == {2: "ccc"}


def test_sweep_grants_grace_to_fresh_unknown_node_claims(tmp_path):
    # узел мог начать клеймить кадры до того, как discovery успел его
    # анонсировать (нет записи в peers вовсе) — свежий клейм не должен
    # протухать раньше ttl только из-за этого
    db, _events, rt = make_runtime(tmp_path, ttl_s=60)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_claim(job["id"], 4, "ghost", now)

    released = rt.sweep(now)

    assert released == []
    assert len(db.claims(job["id"])) == 1


def test_sweep_drops_stale_unknown_node_claims(tmp_path):
    # тот же неанонсированный узел, но клейм старше ttl — больше нет
    # оправдания «ещё не долетел анонс», считаем протухшим
    db, _events, rt = make_runtime(tmp_path, ttl_s=60)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_claim(job["id"], 4, "ghost", now - 61)

    released = rt.sweep(now)

    assert released == [(job["id"], 4)]
    assert db.claims(job["id"]) == []


def test_sweep_never_touches_own_claims(tmp_path):
    db, _events, rt = make_runtime(tmp_path, node_id="aaa")
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    # свой узел не в peers вовсе — не должен считаться "unknown"
    db.upsert_claim(job["id"], 1, "aaa", now - 999)

    released = rt.sweep(now)

    assert released == []
    assert len(db.claims(job["id"])) == 1


def test_sweep_removes_placeholder_only_for_frames_ahead_of_active_render(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_peer("dead", "D", "1.2.3.4", 8720, now - 120, "{}")
    db.upsert_claim(job["id"], 2, "dead", now - 120)   # позади текущего (3)
    db.upsert_claim(job["id"], 5, "dead", now - 120)   # впереди текущего (3)

    removed = []
    rt.register_render(job["id"], writer=lambda f: None,
                       current_frame_provider=lambda: 3,
                       placeholder_remover=removed.append)

    released = rt.sweep(now)

    assert sorted(released) == [(job["id"], 2), (job["id"], 5)]
    assert removed == [5]  # только кадр впереди текущего — unlink


def test_sweep_placeholder_remover_not_called_when_not_registered(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_peer("dead", "D", "1.2.3.4", 8720, now - 120, "{}")
    db.upsert_claim(job["id"], 5, "dead", now - 120)

    # никакого register_render — просто не должно падать
    released = rt.sweep(now)
    assert released == [(job["id"], 5)]


def test_sweep_placeholder_remover_via_real_tmp_files(tmp_path):
    # прогон через настоящую ФС: плейсхолдер впереди курсора реально unlink'ается
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_peer("dead", "D", "1.2.3.4", 8720, now - 120, "{}")
    db.upsert_claim(job["id"], 5, "dead", now - 120)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    placeholder = out_dir / "frame_0005.png"
    placeholder.write_bytes(b"placeholder")

    def remove(frame):
        p = out_dir / f"frame_{frame:04d}.png"
        if p.exists():
            p.unlink()

    rt.register_render(job["id"], writer=lambda f: None,
                       current_frame_provider=lambda: 1,
                       placeholder_remover=remove)
    rt.sweep(now)

    assert not placeholder.exists()


def test_claimed_frames_excludes_own_and_dead_known_peer(tmp_path):
    db, _events, rt = make_runtime(tmp_path, node_id="aaa")
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_peer("bbb", "B", "1.2.3.4", 8720, now, "{}")        # жив
    db.upsert_peer("ccc", "C", "1.2.3.5", 8720, now - 999, "{}")  # протух
    db.upsert_claim(job["id"], 1, "aaa", now)      # свой
    db.upsert_claim(job["id"], 2, "bbb", now)      # чужой живой
    db.upsert_claim(job["id"], 3, "ccc", now - 999)  # чужой, узел протух

    assert rt.claimed_frames(job["id"]) == {2}


def test_claimed_frames_grants_grace_to_fresh_unknown_node(tmp_path):
    # тот же грейс, что и в sweep(): узел без записи в peers (анонс ещё не
    # долетел), но со свежим клеймом — считается живым
    db, _events, rt = make_runtime(tmp_path, node_id="aaa", ttl_s=60)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_claim(job["id"], 4, "ghost", now)

    assert rt.claimed_frames(job["id"]) == {4}


def test_claimed_frames_excludes_stale_unknown_node(tmp_path):
    # неанонсированный узел, но клейм старше ttl — грейс исчерпан
    db, _events, rt = make_runtime(tmp_path, node_id="aaa", ttl_s=60)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_claim(job["id"], 4, "ghost", now - 61)

    assert rt.claimed_frames(job["id"]) == set()


def test_claimed_frames_mirrors_sweep_for_ghost_node_with_mixed_claims(tmp_path):
    # ghost-узел (нет в peers) с ОДНИМ протухшим и ОДНИМ свежим клеймом: sweep
    # считает весь узел мёртвым (drop_claims_of сносит оба), поэтому и
    # claimed_frames не должна показывать свежий кадр занятым — иначе свип и
    # планировщик разошлись бы во взгляде на кадр
    db, _events, rt = make_runtime(tmp_path, node_id="aaa", ttl_s=60)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_claim(job["id"], 1, "ghost", now - 61)  # протух
    db.upsert_claim(job["id"], 2, "ghost", now)       # свежий, но узел мёртв

    assert rt.claimed_frames(job["id"]) == set()
    # и sweep действительно освобождает ОБА кадра — проверяем согласованность
    released = {fr for _jid, fr in rt.sweep(now)}
    assert released == {1, 2}


def test_background_sweep_drops_dead_claims_without_run_loop(tmp_path):
    # свип независим от run_loop очереди (важный фикс: раньше он тикал
    # только в простое планировщика и никогда не срабатывал во время
    # активного рендера) — фоновый поток должен освободить протухший клейм
    # сам по себе, в пределах ~1с, без единого вызова run_loop
    db, _events, rt = make_runtime(tmp_path, ttl_s=0.05, sweep_interval=0.05)
    job = db.create_job("x.blend", "S", 1, 10)
    now = time.time()
    db.upsert_peer("dead", "D", "1.2.3.4", 8720, now - 10, "{}")
    db.upsert_claim(job["id"], 1, "dead", now - 10)

    rt.start()
    try:
        deadline = time.time() + 1.0
        while time.time() < deadline and db.claims(job["id"]):
            time.sleep(0.02)
    finally:
        rt.stop()

    assert db.claims(job["id"]) == []


def test_stop_joins_thread_and_start_is_idempotent(tmp_path):
    db, _events, rt = make_runtime(tmp_path, sweep_interval=0.02)
    rt.start()
    rt.start()  # второй старт не должен породить второй поток
    assert rt._thread is not None
    rt.stop()
    assert rt._thread is None


def test_reconcile_render_skips_done_and_live_claims_but_releases_pending(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 8)
    db.update_frame(job["id"], 2, status="DONE")
    db.update_frame(job["id"], 4, status="DONE")
    db.upsert_claim(job["id"], 5, "live", time.time())
    db.upsert_claim(job["id"], 6, "dead", time.time() - 120)
    db.upsert_claim(job["id"], 7, "aaa", time.time())
    db.update_frame(job["id"], 7, status="RENDERING")
    written, removed = [], []
    rt.register_render(job["id"], written.append, lambda: 2, removed.append)

    rt.reconcile_render(job["id"])

    assert written == [4, 5]
    assert removed == [3, 6, 8]


def test_reconcile_render_before_first_frame_protects_all_done(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 3)
    db.update_frame(job["id"], 1, status="DONE")
    db.upsert_claim(job["id"], 2, "live", time.time())
    written, removed = [], []
    rt.register_render(job["id"], written.append, lambda: None, removed.append)

    rt.reconcile_render()

    assert written == [1, 2]
    assert removed == [3]


def test_reconcile_render_ignores_other_job_and_unregistered_render(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 3)
    other = db.create_job("y.blend", "S", 1, 3)
    db.update_frame(job["id"], 3, status="DONE")
    written, removed = [], []
    rt.register_render(job["id"], written.append, lambda: 1, removed.append)

    rt.reconcile_render(other["id"])
    rt.unregister_render()
    rt.reconcile_render(job["id"])

    assert written == removed == []


def test_sweep_preserves_done_placeholder_when_its_claim_expires(tmp_path):
    db, _events, rt = make_runtime(tmp_path)
    job = db.create_job("x.blend", "S", 1, 5)
    now = time.time()
    db.upsert_peer("dead", "D", "1.2.3.4", 8720, now - 120, "{}")
    db.upsert_claim(job["id"], 4, "dead", now - 120)
    db.upsert_claim(job["id"], 5, "dead", now - 120)
    db.update_frame(job["id"], 4, status="DONE")
    done_placeholder = tmp_path / "0004.png"
    pending_placeholder = tmp_path / "0005.png"
    done_placeholder.touch()
    pending_placeholder.touch()
    rt.register_render(job["id"], lambda f: None, lambda: 1,
                       lambda f: (tmp_path / f"{f:04d}.png").unlink())

    released = rt.sweep(now)

    assert sorted(released) == [(job["id"], 4), (job["id"], 5)]
    assert db.claims(job["id"]) == []
    assert done_placeholder.exists()
    assert not pending_placeholder.exists()
