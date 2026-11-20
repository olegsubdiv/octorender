from rman.db import Database
from rman.net import replication as rep


def make_db(tmp_path, name):
    return Database(tmp_path / f"{name}.sqlite3")


def make_job(db, owner="node-a", **over):
    j = db.create_job("x.blend", "S", 1, 3)
    db.update_job(j["id"], _from_network=True, owner_id=owner, **over)
    return db.get_job(j["id"])


def test_job_upsert_roundtrip(tmp_path):
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    assert rep.apply_event(b, rep.job_event(job)) is True
    assert b.get_job(job["id"])["scene"] == "S"
    # повтор — идемпотентен
    assert rep.apply_event(b, rep.job_event(job)) is False


def test_rev_conflict_bigger_wins(tmp_path):
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    rep.apply_event(b, rep.job_event(job))
    # b правит локально (rev 1), a присылает устаревший rev 0 — игнор
    b.update_job(job["id"], scene="Newer")
    stale = rep.job_event(job)
    assert rep.apply_event(b, stale) is False
    assert b.get_job(job["id"])["scene"] == "Newer"
    # a присылает rev 5 — применяется
    a.update_job(job["id"], _from_network=True, scene="Fresh", rev=5)
    assert rep.apply_event(b, rep.job_event(a.get_job(job["id"]))) is True
    assert b.get_job(job["id"])["scene"] == "Fresh"


def test_delete_tombstones_and_blocks_resurrection(tmp_path):
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    rep.apply_event(b, rep.job_event(job))
    assert rep.apply_event(b, rep.delete_event(job["id"])) is True
    assert b.get_job(job["id"]) is None
    # опоздавший upsert не воскрешает
    assert rep.apply_event(b, rep.job_event(job)) is False
    assert b.get_job(job["id"]) is None


def test_claim_lower_node_id_wins(tmp_path):
    db = make_db(tmp_path, "a")
    job = make_job(db)
    assert rep.apply_event(db, rep.claim_event(job["id"], 1, "bbb", 10.0)) is True
    # меньший id перебивает
    assert rep.apply_event(db, rep.claim_event(job["id"], 1, "aaa", 11.0)) is True
    assert db.claims(job["id"])[0]["node_id"] == "aaa"
    # больший — нет
    assert rep.apply_event(db, rep.claim_event(job["id"], 1, "zzz", 12.0)) is False
    # свой — refresh времени
    assert rep.apply_event(db, rep.claim_event(job["id"], 1, "aaa", 99.0)) is True
    assert db.claims(job["id"])[0]["claimed_at"] == 99.0


def test_frame_update_applies_only_for_known_job(tmp_path):
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    evt = rep.frame_event(job["id"], 2, {"status": "DONE",
                                         "output_file": "C:/o/2.png",
                                         "node_id": "node-b"})
    assert rep.apply_event(b, evt) is False  # задачи ещё нет
    rep.apply_event(b, rep.job_event(job))
    assert rep.apply_event(b, evt) is True
    f = [f for f in b.frames(job["id"]) if f["frame"] == 2][0]
    assert f["status"] == "DONE" and f["node_id"] == "node-b"


def test_equal_rev_lower_origin_wins_and_converges(tmp_path):
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    rep.apply_event(b, rep.job_event(job))  # a и b стартуют с одинаковым rev=0

    # имитируем конкурентные правки на обоих узлах при ОДИНАКОВОМ rev,
    # но с разным происхождением — ровно ситуация конфликта из спеки
    a.update_job(job["id"], _from_network=True, scene="FromA", rev=5,
                rev_origin="zzz")
    b.update_job(job["id"], _from_network=True, scene="FromB", rev=5,
                rev_origin="aaa")
    row_a, row_b = a.get_job(job["id"]), b.get_job(job["id"])

    # применяем строку A к B: origin A ("zzz") больше origin B ("aaa") —
    # B не проигрывает при равном rev
    assert rep.apply_event(b, rep.job_event(row_a)) is False
    assert b.get_job(job["id"])["scene"] == "FromB"

    # применяем строку B к A: origin B ("aaa") меньше origin A ("zzz") —
    # A принимает более "младшее" происхождение
    assert rep.apply_event(a, rep.job_event(row_b)) is True
    assert a.get_job(job["id"])["scene"] == "FromB"

    # оба узла сошлись к содержимому меньшего origin
    assert a.get_job(job["id"])["scene"] == b.get_job(job["id"])["scene"] == "FromB"

    # повторная доставка того же (rev, rev_origin) — идемпотентна
    assert rep.apply_event(a, rep.job_event(b.get_job(job["id"]))) is False
    assert rep.apply_event(b, rep.job_event(a.get_job(job["id"]))) is False


def test_enabled_replicates_sort_order_does_not(tmp_path):
    a = Database(tmp_path / "a.sqlite3", node_id="A")
    b = Database(tmp_path / "b.sqlite3", node_id="B")
    job = a.create_job("C:/x/s.blend", "Scene", 1, 3)
    a.update_job(job["id"], owner_id="A", enabled=0)
    a.set_sort_order(job["id"], 99.0)
    ev = rep.job_event(a.get_job(job["id"]))
    assert "enabled" in ev["job"]
    assert "sort_order" not in ev["job"]
    rep.apply_event(b, ev)
    rb = b.get_job(job["id"])
    assert rb["enabled"] == 0          # флаг доехал
    assert rb["sort_order"] != 99.0    # порядок локальный, назначен на B


def test_approved_replicates(tmp_path):
    a = Database(tmp_path / "a.sqlite3", node_id="A")
    b = Database(tmp_path / "b.sqlite3", node_id="B")
    job = a.create_job("C:/x/s.blend", "Scene", 1, 3)
    a.update_job(job["id"], owner_id="A", enabled=1, approved=1)
    ev = rep.job_event(a.get_job(job["id"]))
    assert "approved" in ev["job"]
    rep.apply_event(b, ev)
    rb = b.get_job(job["id"])
    assert rb["approved"] == 1  # флаг доехал


def test_variant_fields_replicate_on_first_contact(tmp_path):
    # первый контакт (local is None в _apply_job_upsert -> insert_job_row) —
    # именно тот путь, где список колонок легче всего рассинхронить с
    # _JOB_COLS и молча потерять новые поля
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    a.update_job(job["id"], view_layer="RenderLayer", camera="Camera.001",
                collections_json='[{"name":"Props","render":true}]',
                bundle_id="bundle-1", output_resolved="//out/RenderLayer/")
    row = a.get_job(job["id"])
    ev = rep.job_event(row)
    for field in ("view_layer", "camera", "collections_json", "bundle_id",
                  "output_resolved"):
        assert field in ev["job"]
    assert rep.apply_event(b, ev) is True
    got = b.get_job(job["id"])
    assert got["view_layer"] == "RenderLayer"
    assert got["camera"] == "Camera.001"
    assert got["collections_json"] == '[{"name":"Props","render":true}]'
    assert got["bundle_id"] == "bundle-1"
    assert got["output_resolved"] == "//out/RenderLayer/"


def test_variant_fields_replicate_on_update(tmp_path):
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    rep.apply_event(b, rep.job_event(job))  # b уже знает задачу
    a.update_job(job["id"], _from_network=True, rev=1,
                view_layer="RenderLayer", bundle_id="bundle-1")
    assert rep.apply_event(b, rep.job_event(a.get_job(job["id"]))) is True
    got = b.get_job(job["id"])
    assert got["view_layer"] == "RenderLayer"
    assert got["bundle_id"] == "bundle-1"


def test_extra_args_stays_local_not_in_job_cols():
    # регресс решения этапа A: extra_args — код (аргументы командной
    # строки), не данные — остаётся ЛОКАЛЬНЫМ и НЕ должен появиться в
    # _JOB_COLS вслед за вариантными полями этапа B
    assert "extra_args" not in rep._JOB_COLS


def test_snapshot_merge_late_joiner(tmp_path):
    a, c = make_db(tmp_path, "a"), make_db(tmp_path, "c")
    j1, j2 = make_job(a), make_job(a, owner="node-b")
    a.tombstone(j2["id"])
    changed = rep.merge_snapshot(c, rep.snapshot(a))
    assert changed >= 1
    assert c.get_job(j1["id"]) is not None
    assert c.get_job(j2["id"]) is None and c.is_tombstoned(j2["id"])


def _foreign_done_row(job_id="fj1"):
    return {"id": job_id, "blend_path": "C:/r.blend", "scene": "S",
            "frame_start": 1, "frame_end": 2, "blender_id": None,
            "output_override": None, "status": "DONE", "error": None,
            "created_at": 0.0, "scenes_json": None, "file_format": None,
            "engine": None, "owner_id": "zzz", "rev": 1, "manifest_json": None,
            "warnings_json": None, "rev_origin": "zzz", "enabled": 1,
            "approved": 1, "view_layer": None, "camera": None,
            "collections_json": None, "bundle_id": None, "output_resolved": None}


def test_job_event_excludes_hidden_at(tmp_path):
    db = make_db(tmp_path, "a")
    job = db.create_job("C:/a.blend", "S", 1, 2)
    db.update_job(job["id"], hidden_at=1.0)
    ev = rep.job_event(db.get_job(job["id"]))
    assert "hidden_at" not in ev["job"]


def test_upsert_done_preserves_hidden_at(tmp_path):
    db = make_db(tmp_path, "b")
    row = _foreign_done_row()
    rep.apply_event(db, {"type": "job_upsert", "job": row})
    db.update_job(row["id"], _from_network=True, hidden_at=1.0)
    row2 = dict(row, rev=2, error="note")   # владелец бампнул rev, всё ещё DONE
    rep.apply_event(db, {"type": "job_upsert", "job": row2})
    assert db.get_job(row["id"])["hidden_at"] == 1.0


def test_upsert_non_done_clears_hidden_at(tmp_path):
    db = make_db(tmp_path, "c")
    row = _foreign_done_row()
    rep.apply_event(db, {"type": "job_upsert", "job": row})
    db.update_job(row["id"], _from_network=True, hidden_at=1.0)
    row2 = dict(row, rev=2, status="QUEUED")  # владелец сделал retry
    rep.apply_event(db, {"type": "job_upsert", "job": row2})
    assert db.get_job(row["id"])["hidden_at"] is None


def test_stale_non_done_upsert_keeps_hidden_at(tmp_path):
    db = make_db(tmp_path, "d")
    row = _foreign_done_row()
    rep.apply_event(db, {"type": "job_upsert", "job": row})
    db.update_job(row["id"], _from_network=True, hidden_at=1.0)
    # локально бампим rev для создания версионного конфликта
    db.update_job(row["id"], error="x")  # rev=2 после бампа
    # входящий устаревший upsert: rev=1, status=QUEUED (не-DONE)
    stale_row = dict(row, status="QUEUED")  # rev остаётся 1
    result = rep.apply_event(db, {"type": "job_upsert", "job": stale_row})
    assert result is False  # устаревший — игнор
    assert db.get_job(row["id"])["hidden_at"] == 1.0  # hidden_at не сбросился


def test_force_network_replicates_and_defaults_from_old_node(tmp_path):
    # спека 2026-09-21: флаг — данные, едет в _JOB_COLS (гейт на воркере);
    # строка от узла старой версии (без поля) не ломает NOT NULL-колонку
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    a.update_job(job["id"], force_network=1)
    ev = rep.job_event(a.get_job(job["id"]))
    assert ev["job"]["force_network"] == 1
    assert rep.apply_event(b, ev) is True
    assert b.get_job(job["id"])["force_network"] == 1
    # первый контакт без поля (старый узел)
    old = _foreign_done_row("old1")
    assert rep.apply_event(b, {"type": "job_upsert", "job": old}) is True
    assert b.get_job("old1")["force_network"] == 0
    # обновление без поля от старого узла — тоже не падает
    old2 = {**old, "rev": 2, "status": "QUEUED"}
    assert rep.apply_event(b, {"type": "job_upsert", "job": old2}) is True
    assert b.get_job("old1")["force_network"] == 0


def test_stale_progress_and_snapshot_cannot_reopen_done_frame(tmp_path):
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    rep.apply_event(b, rep.job_event(job))
    stale_snapshot = rep.snapshot(a)
    done = rep.frame_event(job["id"], 1, {"status": "DONE", "node_id": "node-a"})
    assert rep.apply_event(b, done)
    for status in ("PENDING", "RENDERING", "FAILED"):
        assert not rep.apply_event(b, rep.frame_event(job["id"], 1, {"status": status}))
    rep.merge_snapshot(b, stale_snapshot)
    assert b.get_frame(job["id"], 1)["status"] == "DONE"


def test_reset_generation_replicates_and_blocks_old_done(tmp_path):
    a, b = make_db(tmp_path, "a"), make_db(tmp_path, "b")
    job = make_job(a)
    rep.apply_event(b, rep.job_event(job))
    done = rep.frame_event(job["id"], 1, {"status": "DONE", "generation": 0})
    rep.apply_event(a, done)
    rep.apply_event(b, done)
    stale = rep.snapshot(a)
    assert a.reset_frame_if_done(job["id"], 1, status="PENDING", output_file=None)
    rep.merge_snapshot(b, rep.snapshot(a))
    row = b.get_frame(job["id"], 1)
    assert row["status"] == "PENDING" and row["generation"] == 1
    assert not rep.apply_event(b, done)
    rep.merge_snapshot(b, stale)
    assert b.get_frame(job["id"], 1)["status"] == "PENDING"
    assert rep.apply_event(b, rep.frame_event(job["id"], 1,
                                            {"status": "DONE", "generation": 1}))


def test_done_replica_retains_local_file_delivery_and_provenance(tmp_path):
    db = Database(tmp_path / "owner.sqlite3", node_id="node-a")
    job = make_job(db)
    path = tmp_path / "frame.png"
    path.write_bytes(b"real image")
    db.update_frame(job["id"], 1, status="DONE", output_file=str(path),
                    node_id="node-a", started_at=10, finished_at=20, delivered=1)
    rep.apply_event(db, rep.frame_event(job["id"], 1,
                                      {"status": "DONE", "output_file": "Z:/worker/1.png",
                                       "node_id": "node-b", "started_at": 30,
                                       "finished_at": 40, "delivered": 0}))
    row = db.get_frame(job["id"], 1)
    assert row["output_file"] == str(path)
    assert row["node_id"] == "node-a"
    assert (row["started_at"], row["finished_at"], row["delivered"]) == (10, 20, 1)
    assert path.read_bytes() == b"real image"


def test_placeholder_does_not_preserve_foreign_path(tmp_path):
    db = make_db(tmp_path, "a")
    job = make_job(db)
    path = tmp_path / "placeholder.png"
    path.touch()
    db.update_frame(job["id"], 1, status="DONE", output_file=str(path))
    rep.apply_event(db, rep.frame_event(job["id"], 1,
                                      {"status": "DONE", "output_file": "Z:/worker/1.png"}))
    assert db.get_frame(job["id"], 1)["output_file"] == "Z:/worker/1.png"


def test_owner_legacy_file_keeps_original_metadata(tmp_path):
    db = Database(tmp_path / "owner.sqlite3", node_id="node-a")
    job = make_job(db)
    path = tmp_path / "legacy.png"
    path.write_bytes(b"existing image")
    db.update_frame(job["id"], 1, status="DONE", output_file=str(path), finished_at=20)
    rep.apply_event(db, rep.frame_event(job["id"], 1,
                                      {"status": "DONE", "node_id": "node-b",
                                       "finished_at": 40, "output_file": "Z:/worker.png"}))
    row = db.get_frame(job["id"], 1)
    assert row["node_id"] is None and row["finished_at"] == 20
    assert row["output_file"] == str(path)
