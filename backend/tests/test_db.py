import json
import sqlite3

import pytest
from rman.db import Database, SCHEMA_VERSION
from rman.models import JobStatus, FrameStatus


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "test.sqlite3")


V1_SCHEMA = """
CREATE TABLE jobs(
  id TEXT PRIMARY KEY, blend_path TEXT NOT NULL, scene TEXT NOT NULL,
  frame_start INTEGER NOT NULL, frame_end INTEGER NOT NULL,
  blender_id TEXT, output_override TEXT,
  priority INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL, error TEXT, created_at REAL NOT NULL);
CREATE TABLE frames(
  job_id TEXT NOT NULL, frame INTEGER NOT NULL, status TEXT NOT NULL,
  output_file TEXT, started_at REAL, finished_at REAL,
  PRIMARY KEY(job_id, frame));
"""


def test_migrates_v1_to_v2_preserving_priority_order(tmp_path):
    p = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(str(p))
    conn.executescript(V1_SCHEMA)
    # b раньше c (created); different scene/frame ranges per row to prove the
    # backfill synthesizes scenes_json from each row's own data
    rows = [("a", 0, 100.0, "SceneA", 1, 10), ("b", 5, 200.0, "SceneB", 5, 20),
            ("c", 5, 150.0, "SceneC", 2, 8)]
    for jid, prio, created, scene, fs, fe in rows:
        conn.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (jid, "x.blend", scene, fs, fe, None, None, prio, "QUEUED", None, created))
    conn.commit()
    conn.close()

    db = Database(p)
    jobs = db.list_jobs()
    assert [j["id"] for j in jobs] == ["c", "b", "a"]  # prio DESC, created ASC
    assert jobs[0]["sort_order"] < jobs[1]["sort_order"] < jobs[2]["sort_order"]
    v = db.conn.execute("PRAGMA user_version").fetchone()["user_version"]
    assert v == SCHEMA_VERSION

    by_id = {j["id"]: j for j in jobs}
    for jid, _prio, _created, scene, fs, fe in rows:
        row = by_id[jid]
        assert row["scenes_json"], f"scenes_json not backfilled for {jid}"
        scenes = json.loads(row["scenes_json"])
        assert scenes == [{"name": scene, "frame_start": fs, "frame_end": fe,
                            "camera": None, "engine": None, "output_path": "",
                            "file_format": None}]


def test_new_jobs_append_to_end(tmp_path):
    db = Database(tmp_path / "n.sqlite3")
    a = db.create_job("a.blend", "S", 1, 1)
    b = db.create_job("b.blend", "S", 1, 1)
    assert b["sort_order"] > a["sort_order"]
    assert [j["id"] for j in db.list_jobs()] == [a["id"], b["id"]]


def make_job(db, **kw):
    args = dict(blend_path="C:/x/scene.blend", scene="Scene",
                frame_start=1, frame_end=5, blender_id=None,
                output_override=None)
    args.update(kw)
    return db.create_job(**args)


def test_create_job_creates_pending_frames(db):
    job = make_job(db)
    assert job["status"] == JobStatus.QUEUED
    frames = db.frames(job["id"])
    assert [f["frame"] for f in frames] == [1, 2, 3, 4, 5]
    assert all(f["status"] == FrameStatus.PENDING for f in frames)
    assert db.frame_counts(job["id"]) == {
        "total": 5, "done": 0, "failed": 0, "awaiting_delivery": 0,
    }


def test_list_jobs_ordering(db):
    a = make_job(db)
    b = make_job(db)
    c = make_job(db)
    db.update_job(b["id"], sort_order=-1)  # b перемещён в начало очереди
    ids = [j["id"] for j in db.list_jobs()]
    assert ids == [b["id"], a["id"], c["id"]]


def test_update_job_and_frame(db):
    job = make_job(db)
    db.update_job(job["id"], status=JobStatus.RENDERING)
    assert db.get_job(job["id"])["status"] == JobStatus.RENDERING
    db.update_frame(job["id"], 1, status=FrameStatus.DONE, output_file="a_0001.png")
    assert db.frame_counts(job["id"])["done"] == 1
    assert db.first_pending_frame(job["id"]) == 2


def test_delete_job_removes_frames(db):
    job = make_job(db)
    db.delete_job(job["id"])
    assert db.get_job(job["id"]) is None
    assert db.frames(job["id"]) == []


def test_persistence_across_reopen(db, tmp_path):
    job = make_job(db)
    db2 = Database(tmp_path / "test.sqlite3")
    assert db2.get_job(job["id"])["blend_path"] == "C:/x/scene.blend"


def test_update_rejects_unknown_fields(db):
    job = make_job(db)
    with pytest.raises(ValueError):
        db.update_job(job["id"], nonsense="x")
    with pytest.raises(ValueError):
        db.update_frame(job["id"], 1, nonsense="x")


def test_update_with_no_fields_is_noop(db):
    job = make_job(db)
    db.update_job(job["id"])
    db.update_frame(job["id"], 1)
    assert db.get_job(job["id"])["status"] == JobStatus.QUEUED


def test_frame_analytics(tmp_path):
    db = Database(tmp_path / "s.sqlite3")
    j = db.create_job("x.blend", "S", 1, 3)
    db.update_frame(j["id"], 1, status="DONE", started_at=100.0, finished_at=110.0,
                    output_file="C:/r/0001.png")
    db.update_frame(j["id"], 2, status="DONE", started_at=110.0, finished_at=130.0,
                    output_file="C:/r/0002.png")
    assert db.avg_frame_seconds(j["id"]) == 15.0
    assert db.render_started_at(j["id"]) == 100.0
    assert db.last_done_frame(j["id"])["frame"] == 2

def test_frame_analytics_empty(tmp_path):
    db = Database(tmp_path / "e.sqlite3")
    j = db.create_job("x.blend", "S", 1, 3)
    assert db.avg_frame_seconds(j["id"]) is None
    assert db.render_started_at(j["id"]) is None
    assert db.last_done_frame(j["id"]) is None


def test_migrates_v2_to_v3(tmp_path):
    # Реальный v2 = текущая схема минус новые колонки. Строим руками:
    p2 = tmp_path / "real_v2.sqlite3"
    conn = sqlite3.connect(str(p2))
    conn.executescript("""
    CREATE TABLE jobs(id TEXT PRIMARY KEY, blend_path TEXT NOT NULL,
      scene TEXT NOT NULL, frame_start INTEGER NOT NULL, frame_end INTEGER NOT NULL,
      blender_id TEXT, output_override TEXT, priority INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL, error TEXT, created_at REAL NOT NULL,
      sort_order REAL NOT NULL DEFAULT 0, scenes_json TEXT, file_format TEXT,
      engine TEXT);
    CREATE TABLE frames(job_id TEXT NOT NULL, frame INTEGER NOT NULL,
      status TEXT NOT NULL, output_file TEXT, started_at REAL, finished_at REAL,
      PRIMARY KEY(job_id, frame));
    PRAGMA user_version=2;
    """)
    conn.execute("INSERT INTO jobs(id, blend_path, scene, frame_start, frame_end,"
                 " status, created_at) VALUES('j1','x.blend','S',1,2,'QUEUED',1.0)")
    conn.commit(); conn.close()

    db3 = Database(p2)
    cols = {r["name"] for r in db3.conn.execute("PRAGMA table_info(jobs)")}
    assert {"owner_id", "rev", "manifest_json", "warnings_json"} <= cols
    fcols = {r["name"] for r in db3.conn.execute("PRAGMA table_info(frames)")}
    assert {"node_id", "delivered"} <= fcols
    names = {r["name"] for r in db3.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"claims", "peers", "deleted_jobs"} <= names
    v = db3.conn.execute("PRAGMA user_version").fetchone()["user_version"]
    assert v == SCHEMA_VERSION


def test_migrates_v3_without_rev_origin_gets_column(tmp_path):
    # rev_origin шёл не в одном релизе с остальными колонками v3 — независимый
    # guard в _migrate добавляет его отдельно, даже если БД уже на v3
    # (user_version=3, все остальные v3-таблицы/колонки на месте). Строим
    # руками полную v3-схему МИНУС rev_origin.
    p = tmp_path / "v3_no_rev_origin.sqlite3"
    conn = sqlite3.connect(str(p))
    conn.executescript("""
    CREATE TABLE jobs(
      id TEXT PRIMARY KEY,
      blend_path TEXT NOT NULL,
      scene TEXT NOT NULL,
      frame_start INTEGER NOT NULL,
      frame_end INTEGER NOT NULL,
      blender_id TEXT,
      output_override TEXT,
      priority INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL,
      error TEXT,
      created_at REAL NOT NULL,
      sort_order REAL NOT NULL DEFAULT 0,
      scenes_json TEXT,
      file_format TEXT,
      engine TEXT,
      owner_id TEXT,
      rev INTEGER NOT NULL DEFAULT 0,
      manifest_json TEXT,
      warnings_json TEXT
    );
    CREATE TABLE frames(
      job_id TEXT NOT NULL,
      frame INTEGER NOT NULL,
      status TEXT NOT NULL,
      output_file TEXT,
      started_at REAL,
      finished_at REAL,
      node_id TEXT,
      delivered INTEGER NOT NULL DEFAULT 1,
      PRIMARY KEY(job_id, frame)
    );
    CREATE TABLE claims(
      job_id TEXT NOT NULL, frame INTEGER NOT NULL, node_id TEXT NOT NULL,
      claimed_at REAL NOT NULL, PRIMARY KEY(job_id, frame));
    CREATE TABLE peers(
      node_id TEXT PRIMARY KEY, name TEXT, address TEXT, api_port INTEGER,
      last_seen REAL, status_json TEXT);
    CREATE TABLE deleted_jobs(
      job_id TEXT PRIMARY KEY, deleted_at REAL NOT NULL);
    PRAGMA user_version=3;
    """)
    conn.execute(
        "INSERT INTO jobs(id, blend_path, scene, frame_start, frame_end, status,"
        " created_at, owner_id, rev) VALUES('j1','x.blend','S',1,2,'QUEUED',1.0,"
        "'node-a',5)")
    conn.commit()
    conn.close()

    db = Database(p)
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(jobs)")}
    assert "rev_origin" in cols
    row = db.get_job("j1")
    assert row["owner_id"] == "node-a" and row["rev"] == 5  # старые строки живы
    assert row["rev_origin"] is None
    v = db.conn.execute("PRAGMA user_version").fetchone()["user_version"]
    assert v == SCHEMA_VERSION


def test_update_job_bumps_rev_locally_but_not_from_network(tmp_path):
    db = Database(tmp_path / "r.sqlite3")
    j = db.create_job("x.blend", "S", 1, 2)
    assert j["rev"] == 0
    db.update_job(j["id"], status="PAUSED")
    assert db.get_job(j["id"])["rev"] == 1
    db.update_job(j["id"], _from_network=True, status="QUEUED", rev=7)
    got = db.get_job(j["id"])
    assert got["rev"] == 7 and got["status"] == "QUEUED"


def test_backfill_owner_and_tombstone(tmp_path):
    db = Database(tmp_path / "o.sqlite3")
    j = db.create_job("x.blend", "S", 1, 2)
    db.backfill_owner("node-a")
    assert db.get_job(j["id"])["owner_id"] == "node-a"
    assert db.get_job(j["id"])["rev"] == 0  # backfill без bump
    db.tombstone(j["id"])
    assert db.get_job(j["id"]) is None
    assert db.is_tombstoned(j["id"])


def test_insert_job_row_roundtrip(tmp_path):
    db = Database(tmp_path / "ins.sqlite3")
    src = Database(tmp_path / "src.sqlite3")
    job = src.create_job("x.blend", "S", 1, 3)
    src.update_job(job["id"], _from_network=True, owner_id="node-a", rev=3)
    row = src.get_job(job["id"])
    db.insert_job_row(row)
    got = db.get_job(job["id"])
    assert got == row
    assert db.frames(job["id"]) == []  # no frames created


def test_update_frame_creates_missing_row(tmp_path):
    db = Database(tmp_path / "uf.sqlite3")
    j = db.create_job("x.blend", "S", 1, 3)
    # frame 2 already exists (create_job made frames 1..3); delete it to
    # simulate a replica that only ever heard about this job via events
    db.conn.execute("DELETE FROM frames WHERE job_id=? AND frame=2", (j["id"],))
    db.conn.commit()
    db.update_frame(j["id"], 2, status="DONE", output_file="C:/o/2.png")
    f = [f for f in db.frames(j["id"]) if f["frame"] == 2][0]
    assert f["status"] == "DONE" and f["output_file"] == "C:/o/2.png"


def test_update_frame_existing_row_untouched_by_insert_or_ignore(db):
    job = make_job(db)
    db.update_frame(job["id"], 1, status=FrameStatus.RENDERING)
    db.update_frame(job["id"], 1, status=FrameStatus.DONE, output_file="a.png")
    f = [f for f in db.frames(job["id"]) if f["frame"] == 1][0]
    assert f["status"] == FrameStatus.DONE and f["output_file"] == "a.png"


def test_tombstones_listing(tmp_path):
    db = Database(tmp_path / "ts.sqlite3")
    j1 = db.create_job("x.blend", "S", 1, 2)
    j2 = db.create_job("y.blend", "S", 1, 2)
    db.tombstone(j1["id"])
    ts = db.tombstones()
    assert [t["job_id"] for t in ts] == [j1["id"]]
    assert "deleted_at" in ts[0]


def test_extra_args_column_roundtrip(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    job = db.create_job("a.blend", "Scene", 1, 5)
    assert db.get_job(job["id"])["extra_args"] is None
    db.update_job(job["id"], extra_args="--threads 8")
    assert db.get_job(job["id"])["extra_args"] == "--threads 8"


def test_migrates_v6_to_v7(tmp_path):
    # тот же приём, что в test_migrates_v2_to_v3: собрать РЕАЛЬНУЮ базу старой
    # схемы сырым sqlite3 и открыть её через Database. Открывать базу, уже
    # созданную текущим кодом, бессмысленно — колонка там есть с самого начала
    # и тест не проверял бы миграцию вовсе
    p = tmp_path / "real_v6.sqlite3"
    conn = sqlite3.connect(str(p))
    conn.executescript("""
    CREATE TABLE jobs(
      id TEXT PRIMARY KEY, blend_path TEXT NOT NULL, scene TEXT NOT NULL,
      frame_start INTEGER NOT NULL, frame_end INTEGER NOT NULL,
      blender_id TEXT, output_override TEXT,
      priority INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL, error TEXT, created_at REAL NOT NULL,
      sort_order REAL NOT NULL DEFAULT 0, scenes_json TEXT, file_format TEXT,
      engine TEXT, owner_id TEXT, rev INTEGER NOT NULL DEFAULT 0,
      manifest_json TEXT, warnings_json TEXT, rev_origin TEXT,
      enabled INTEGER NOT NULL DEFAULT 1, approved INTEGER NOT NULL DEFAULT 0,
      packed_blend_path TEXT);
    CREATE TABLE frames(job_id TEXT NOT NULL, frame INTEGER NOT NULL,
      status TEXT NOT NULL, output_file TEXT, started_at REAL, finished_at REAL,
      node_id TEXT, delivered INTEGER NOT NULL DEFAULT 1,
      PRIMARY KEY(job_id, frame));
    PRAGMA user_version=6;
    """)
    conn.execute("INSERT INTO jobs(id, blend_path, scene, frame_start,"
                 " frame_end, status, created_at)"
                 " VALUES('j1','x.blend','S',1,2,'QUEUED',1.0)")
    conn.commit(); conn.close()

    db = Database(p)
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(jobs)")}
    assert "extra_args" in cols
    # существующая задача пережила миграцию и получила NULL в новой колонке
    assert db.get_job("j1")["extra_args"] is None
    v = db.conn.execute("PRAGMA user_version").fetchone()["user_version"]
    assert v == SCHEMA_VERSION
    # (стейл-пин "SCHEMA_VERSION == 7" из этапа A снят здесь: он документировал
    # "это последняя версия" на момент своего появления и стал ложным при
    # бампе до v8 — актуальный пин теперь в test_migrates_v7_to_v8 ниже)


def test_migrates_v7_to_v8(tmp_path):
    # тот же приём: собрать РЕАЛЬНУЮ базу схемы v7 (с extra_args, добавленной
    # в прошлом этапе) сырым sqlite3 и открыть её через Database
    p = tmp_path / "real_v7.sqlite3"
    conn = sqlite3.connect(str(p))
    conn.executescript("""
    CREATE TABLE jobs(
      id TEXT PRIMARY KEY, blend_path TEXT NOT NULL, scene TEXT NOT NULL,
      frame_start INTEGER NOT NULL, frame_end INTEGER NOT NULL,
      blender_id TEXT, output_override TEXT,
      priority INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL, error TEXT, created_at REAL NOT NULL,
      sort_order REAL NOT NULL DEFAULT 0, scenes_json TEXT, file_format TEXT,
      engine TEXT, owner_id TEXT, rev INTEGER NOT NULL DEFAULT 0,
      manifest_json TEXT, warnings_json TEXT, rev_origin TEXT,
      enabled INTEGER NOT NULL DEFAULT 1, approved INTEGER NOT NULL DEFAULT 0,
      packed_blend_path TEXT, extra_args TEXT);
    CREATE TABLE frames(job_id TEXT NOT NULL, frame INTEGER NOT NULL,
      status TEXT NOT NULL, output_file TEXT, started_at REAL, finished_at REAL,
      node_id TEXT, delivered INTEGER NOT NULL DEFAULT 1,
      PRIMARY KEY(job_id, frame));
    PRAGMA user_version=7;
    """)
    conn.execute("INSERT INTO jobs(id, blend_path, scene, frame_start,"
                 " frame_end, status, created_at)"
                 " VALUES('j1','x.blend','S',1,2,'QUEUED',1.0)")
    conn.commit(); conn.close()

    db = Database(p)
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(jobs)")}
    assert {"view_layer", "camera", "collections_json", "bundle_id",
            "output_resolved"} <= cols
    # существующая задача пережила миграцию и получила NULL в новых колонках
    row = db.get_job("j1")
    assert row["view_layer"] is None
    assert row["camera"] is None
    assert row["collections_json"] is None
    assert row["bundle_id"] is None
    assert row["output_resolved"] is None
    v = db.conn.execute("PRAGMA user_version").fetchone()["user_version"]
    assert v == SCHEMA_VERSION


def test_variant_fields_column_roundtrip(tmp_path):
    # ДАННЫЕ задачи (не код) — в отличие от extra_args, эти пять реплицируются
    # (см. test_replication.py); здесь только локальная запись/чтение через
    # update_job/get_job
    db = Database(tmp_path / "v.sqlite3")
    job = db.create_job("a.blend", "Scene", 1, 5)
    row = db.get_job(job["id"])
    assert row["view_layer"] is None
    assert row["camera"] is None
    assert row["collections_json"] is None
    assert row["bundle_id"] is None
    assert row["output_resolved"] is None
    db.update_job(job["id"], view_layer="RenderLayer", camera="Camera.001",
                 collections_json='[{"name":"Props","render":true}]',
                 bundle_id="bundle-1", output_resolved="//out/RenderLayer/")
    got = db.get_job(job["id"])
    assert got["view_layer"] == "RenderLayer"
    assert got["camera"] == "Camera.001"
    assert got["collections_json"] == '[{"name":"Props","render":true}]'
    assert got["bundle_id"] == "bundle-1"
    assert got["output_resolved"] == "//out/RenderLayer/"


def test_insert_job_row_carries_variant_fields(tmp_path):
    # регресс на конкретный класс бага: insert_job_row используется, когда
    # реплика видит задачу ВПЕРВЫЕ (local is None в _apply_job_upsert) —
    # если её список колонок не синхронен с _JOB_COLS, новые поля тихо
    # теряются именно в этом (самом частом для новых задач) пути
    src = Database(tmp_path / "src.sqlite3")
    dst = Database(tmp_path / "dst.sqlite3")
    job = src.create_job("x.blend", "S", 1, 3)
    src.update_job(job["id"], view_layer="RenderLayer", camera="Camera.001",
                   collections_json='[{"name":"Props","render":true}]',
                   bundle_id="bundle-1", output_resolved="//out/RenderLayer/")
    row = src.get_job(job["id"])
    dst.insert_job_row(row)
    got = dst.get_job(job["id"])
    assert got["view_layer"] == "RenderLayer"
    assert got["camera"] == "Camera.001"
    assert got["collections_json"] == '[{"name":"Props","render":true}]'
    assert got["bundle_id"] == "bundle-1"
    assert got["output_resolved"] == "//out/RenderLayer/"


def test_mark_frame_done_if_not_atomic_guard(db):
    job = make_job(db)
    ok1 = db.mark_frame_done_if_not(job["id"], 1, status=FrameStatus.DONE,
                                    output_file="a.png", node_id="worker-a",
                                    delivered=1)
    assert ok1 is True
    f = [f for f in db.frames(job["id"]) if f["frame"] == 1][0]
    assert f["status"] == FrameStatus.DONE and f["output_file"] == "a.png"
    assert f["node_id"] == "worker-a"

    # second call: frame already DONE — guard refuses, fields untouched
    ok2 = db.mark_frame_done_if_not(job["id"], 1, status=FrameStatus.DONE,
                                    output_file="b.png", node_id="worker-b",
                                    delivered=1)
    assert ok2 is False
    f2 = [f for f in db.frames(job["id"]) if f["frame"] == 1][0]
    assert f2["output_file"] == "a.png"  # unchanged, not overwritten by loser
    assert f2["node_id"] == "worker-a"


def test_mark_frame_done_if_not_creates_missing_row(tmp_path):
    db = Database(tmp_path / "mf.sqlite3")
    j = db.create_job("x.blend", "S", 1, 3)
    db.conn.execute("DELETE FROM frames WHERE job_id=? AND frame=2", (j["id"],))
    db.conn.commit()
    ok = db.mark_frame_done_if_not(j["id"], 2, status=FrameStatus.DONE,
                                   output_file="c.png")
    assert ok is True
    f = [f for f in db.frames(j["id"]) if f["frame"] == 2][0]
    assert f["status"] == FrameStatus.DONE and f["output_file"] == "c.png"


def test_new_job_enabled_by_default(tmp_path):
    db = Database(tmp_path / "d.sqlite3")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    assert db.get_job(job["id"])["enabled"] == 1


def test_analyzing_job_created_disabled(tmp_path):
    # путь add_job (UI «добавить файл»): новый файл должен требовать явного
    # первого апрува — enabled=0 сразу с создания, а не только после анализа
    db = Database(tmp_path / "an.sqlite3")
    job = db.create_job_analyzing("C:/x/s.blend")
    assert job["enabled"] == 0
    assert db.get_job(job["id"])["enabled"] == 0


def test_set_sort_order_is_local_no_rev_bump(tmp_path):
    db = Database(tmp_path / "d.sqlite3", node_id="A")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    rev0 = db.get_job(job["id"])["rev"]
    db.set_sort_order(job["id"], 42.0)
    row = db.get_job(job["id"])
    assert row["sort_order"] == 42.0
    assert row["rev"] == rev0  # локальный порядок не реплицируется → rev не растёт


def test_migration_paused_becomes_queued(tmp_path):
    # PAUSED->QUEUED — это ОДНОРАЗОВый апгрейд v3->v4, а не правка при каждом
    # открытии: строим настоящую v3-БД (без колонки enabled) с приостановленной
    # задачей, открываем через Database — миграция v3->v4 должна снять паузу.
    p = tmp_path / "v3_paused.sqlite3"
    conn = sqlite3.connect(str(p))
    conn.executescript("""
    CREATE TABLE jobs(
      id TEXT PRIMARY KEY, blend_path TEXT NOT NULL, scene TEXT NOT NULL,
      frame_start INTEGER NOT NULL, frame_end INTEGER NOT NULL,
      blender_id TEXT, output_override TEXT, priority INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL, error TEXT, created_at REAL NOT NULL,
      sort_order REAL NOT NULL DEFAULT 0, scenes_json TEXT, file_format TEXT,
      engine TEXT, owner_id TEXT, rev INTEGER NOT NULL DEFAULT 0,
      manifest_json TEXT, warnings_json TEXT, rev_origin TEXT);
    CREATE TABLE frames(job_id TEXT NOT NULL, frame INTEGER NOT NULL,
      status TEXT NOT NULL, output_file TEXT, started_at REAL, finished_at REAL,
      node_id TEXT, delivered INTEGER NOT NULL DEFAULT 1,
      PRIMARY KEY(job_id, frame));
    PRAGMA user_version=3;
    """)
    conn.execute("INSERT INTO jobs(id, blend_path, scene, frame_start, frame_end,"
                 " status, created_at) VALUES('j1','x.blend','S',1,3,'PAUSED',1.0)")
    conn.commit()
    conn.close()

    db = Database(p)  # v3->v4 миграция прогоняется при открытии
    assert db.get_job("j1")["status"] == "QUEUED"
    assert db.get_job("j1")["enabled"] == 1  # апгрейд добавил колонку enabled


def test_migrates_v4_to_v5_grandfathers_approved(tmp_path):
    # Реальная v4-БД (jobs без колонки approved, user_version=4) с уже
    # существующей строкой — апгрейд до approval-гейта не должен требовать
    # повторного апрува задач, добавленных до фичи.
    p = tmp_path / "v4_no_approved.sqlite3"
    conn = sqlite3.connect(str(p))
    conn.executescript("""
    CREATE TABLE jobs(
      id TEXT PRIMARY KEY,
      blend_path TEXT NOT NULL,
      scene TEXT NOT NULL,
      frame_start INTEGER NOT NULL,
      frame_end INTEGER NOT NULL,
      blender_id TEXT,
      output_override TEXT,
      priority INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL,
      error TEXT,
      created_at REAL NOT NULL,
      sort_order REAL NOT NULL DEFAULT 0,
      scenes_json TEXT,
      file_format TEXT,
      engine TEXT,
      owner_id TEXT,
      rev INTEGER NOT NULL DEFAULT 0,
      manifest_json TEXT,
      warnings_json TEXT,
      rev_origin TEXT,
      enabled INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE frames(
      job_id TEXT NOT NULL,
      frame INTEGER NOT NULL,
      status TEXT NOT NULL,
      output_file TEXT,
      started_at REAL,
      finished_at REAL,
      node_id TEXT,
      delivered INTEGER NOT NULL DEFAULT 1,
      PRIMARY KEY(job_id, frame)
    );
    CREATE TABLE claims(
      job_id TEXT NOT NULL, frame INTEGER NOT NULL, node_id TEXT NOT NULL,
      claimed_at REAL NOT NULL, PRIMARY KEY(job_id, frame));
    CREATE TABLE peers(
      node_id TEXT PRIMARY KEY, name TEXT, address TEXT, api_port INTEGER,
      last_seen REAL, status_json TEXT);
    CREATE TABLE deleted_jobs(
      job_id TEXT PRIMARY KEY, deleted_at REAL NOT NULL);
    PRAGMA user_version=4;
    """)
    conn.execute(
        "INSERT INTO jobs(id, blend_path, scene, frame_start, frame_end, status,"
        " created_at, enabled) VALUES('j1','x.blend','S',1,2,'QUEUED',1.0,1)")
    conn.commit()
    conn.close()

    db = Database(p)  # v4->v5 миграция прогоняется при открытии
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(jobs)")}
    assert "approved" in cols
    assert db.get_job("j1")["approved"] == 1  # грандфазер существующих строк
    v = db.conn.execute("PRAGMA user_version").fetchone()["user_version"]
    assert v == SCHEMA_VERSION


def test_claims_and_peers_crud(tmp_path):
    db = Database(tmp_path / "c.sqlite3")
    j = db.create_job("x.blend", "S", 1, 5)
    assert db.upsert_claim(j["id"], 1, "node-a", 100.0)
    assert db.claims(j["id"])[0]["node_id"] == "node-a"
    db.drop_expired_claims(older_than=200.0)
    assert db.claims(j["id"]) == []
    db.upsert_claim(j["id"], 2, "node-b", 100.0)
    db.drop_claims_of("node-b")
    assert db.claims(j["id"]) == []
    db.upsert_peer("node-x", "PC-X", "10.0.0.5", 8720, 123.0, "{}")
    db.upsert_peer("node-x", "PC-X", "10.0.0.5", 8720, 456.0, "{}")
    peers = db.peers()
    assert len(peers) == 1 and peers[0]["last_seen"] == 456.0


def test_migration_adds_packed_blend_path(tmp_path):
    # старая БД (v5, без packed_blend_path) открывается новой версией:
    # колонка добавляется, значение NULL, запись работает
    p = tmp_path / "old.sqlite3"
    db = Database(p)
    db.conn.execute("ALTER TABLE jobs DROP COLUMN packed_blend_path")
    db.conn.execute("PRAGMA user_version=5")
    db.conn.commit()
    db.conn.close()

    db2 = Database(p)
    job = db2.create_job("C:/x/s.blend", "Scene", 1, 3)
    assert job["packed_blend_path"] is None
    db2.update_job(job["id"], packed_blend_path="C:/data/packed/x.blend")
    assert db2.get_job(job["id"])["packed_blend_path"] == "C:/data/packed/x.blend"


def test_purge_stale_drops_old_peers_and_tombstones(tmp_path):
    import time as _t
    db = Database(tmp_path / "p.sqlite3", node_id="me")
    now = _t.time()
    db.upsert_peer("fresh", "PC1", "10.0.0.1", 8720, now, "{}")
    db.upsert_peer("stale", "PC2", "10.0.0.2", 8720, now - 30 * 86400, "{}")
    job_old = db.create_job("a.blend", "Scene", 1, 1)
    job_new = db.create_job("b.blend", "Scene", 1, 1)
    db.tombstone(job_old["id"])
    db.tombstone(job_new["id"])
    db.conn.execute("UPDATE deleted_jobs SET deleted_at=? WHERE job_id=?",
                    (now - 60 * 86400, job_old["id"]))
    db.conn.commit()

    removed = db.purge_stale(peers_older_than_s=7 * 86400,
                             tombstones_older_than_s=30 * 86400)

    assert removed == {"peers": 1, "tombstones": 1}
    assert [p["node_id"] for p in db.peers()] == ["fresh"]
    assert db.is_tombstoned(job_new["id"]) is True
    assert db.is_tombstoned(job_old["id"]) is False


def test_schema_v9_has_hidden_at(tmp_path):
    db = Database(tmp_path / "v9.sqlite3")
    cols = {r["name"] for r in
            db.conn.execute("PRAGMA table_info(jobs)").fetchall()}
    assert "hidden_at" in cols
    ver = db.conn.execute("PRAGMA user_version").fetchone()
    assert list(ver.values())[0] == SCHEMA_VERSION


def test_migration_v8_to_v9_adds_hidden_at(tmp_path):
    # «старая» БД без hidden_at: откатить колонку в sqlite нельзя,
    # поэтому строим минимальную старую таблицу jobs вручную
    import sqlite3
    p = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(str(p))
    conn.execute("CREATE TABLE jobs("
                 "id TEXT PRIMARY KEY, blend_path TEXT NOT NULL,"
                 " scene TEXT NOT NULL, frame_start INTEGER NOT NULL,"
                 " frame_end INTEGER NOT NULL, priority INTEGER NOT NULL DEFAULT 0,"
                 " status TEXT NOT NULL, created_at REAL NOT NULL,"
                 " sort_order REAL NOT NULL DEFAULT 0)")
    conn.execute("CREATE TABLE frames(job_id TEXT NOT NULL, frame INTEGER NOT NULL,"
                 " status TEXT NOT NULL, PRIMARY KEY(job_id, frame))")
    conn.execute("INSERT INTO jobs(id, blend_path, scene, frame_start, frame_end,"
                 " status, created_at) VALUES('j1','C:/a.blend','S',1,2,'DONE',0.0)")
    conn.commit()
    conn.close()
    db = Database(p)
    row = db.get_job("j1")
    assert row["hidden_at"] is None


def test_update_job_accepts_hidden_at(tmp_path):
    db = Database(tmp_path / "h.sqlite3")
    job = db.create_job("C:/a.blend", "S", 1, 2)
    db.update_job(job["id"], hidden_at=123.0)
    assert db.get_job(job["id"])["hidden_at"] == 123.0


def test_schema_v10_force_network_default_and_migration(tmp_path):
    # спека 2026-09-21: колонка force_network, дефолт 0, миграция со старой
    # БД без неё (тот же приём, что и v9: старую таблицу строим руками)
    import sqlite3
    p = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(str(p))
    conn.execute("CREATE TABLE jobs("
                 "id TEXT PRIMARY KEY, blend_path TEXT NOT NULL,"
                 " scene TEXT NOT NULL, frame_start INTEGER NOT NULL,"
                 " frame_end INTEGER NOT NULL, priority INTEGER NOT NULL DEFAULT 0,"
                 " status TEXT NOT NULL, created_at REAL NOT NULL,"
                 " sort_order REAL NOT NULL DEFAULT 0)")
    conn.execute("CREATE TABLE frames(job_id TEXT NOT NULL, frame INTEGER NOT NULL,"
                 " status TEXT NOT NULL, PRIMARY KEY(job_id, frame))")
    conn.execute("INSERT INTO jobs(id, blend_path, scene, frame_start, frame_end,"
                 " status, created_at) VALUES('j1','C:/a.blend','S',1,2,'DONE',0.0)")
    conn.commit()
    conn.close()
    db = Database(p)
    assert db.get_job("j1")["force_network"] == 0
    db.update_job("j1", force_network=1)
    assert db.get_job("j1")["force_network"] == 1
    fresh_db = Database(tmp_path / "fresh.sqlite3")
    fresh = fresh_db.create_job("C:/b.blend", "S", 1, 2)
    assert fresh_db.get_job(fresh["id"])["force_network"] == 0


def test_migration_v10_adds_frame_generation_without_losing_progress(tmp_path):
    path = tmp_path / "v10.sqlite3"
    old = Database(path)
    job = old.create_job("x.blend", "S", 1, 2)
    old.update_frame(job["id"], 1, status="DONE", output_file="existing.png")
    old.conn.execute("ALTER TABLE frames DROP COLUMN generation")
    old.conn.execute("PRAGMA user_version=10")
    old.conn.commit()
    old.conn.close()
    upgraded = Database(path)
    row = upgraded.get_frame(job["id"], 1)
    assert row["generation"] == 0 and row["status"] == "DONE"
    assert row["output_file"] == "existing.png"
    assert upgraded.conn.execute("PRAGMA user_version").fetchone()["user_version"] == SCHEMA_VERSION
    upgraded.conn.close()
    reopened = Database(path)
    assert reopened.get_frame(job["id"], 1)["generation"] == 0


def test_reset_frame_increments_generation_once_and_stale_start_is_rejected(db):
    job = db.create_job("x.blend", "S", 1, 2)
    assert db.get_frame(job["id"], 99) is None
    assert db.start_frame_if_not_done(job["id"], 1, started_at=10)
    db.update_frame(job["id"], 1, status="DONE")
    assert not db.start_frame_if_not_done(job["id"], 1, started_at=11)
    assert db.reset_frame_if_done(job["id"], 1, status="PENDING")
    assert not db.reset_frame_if_done(job["id"], 1, status="PENDING")
    assert db.get_frame(job["id"], 1)["generation"] == 1
    assert not db.start_frame_if_not_done(job["id"], 1, generation=0, started_at=12)
    assert db.start_frame_if_not_done(job["id"], 1, generation=1, started_at=13)
    assert db.get_frame(job["id"], 1)["started_at"] == 13


def test_start_frame_creates_missing_row_only_in_legacy_generation(db):
    job = db.create_job("x.blend", "S", 1, 2)
    db.replace_frames(job["id"], 1, 1)
    assert not db.start_frame_if_not_done(job["id"], 2, generation=1)
    assert db.start_frame_if_not_done(job["id"], 2, generation=0)
    assert db.get_frame(job["id"], 2)["status"] == "RENDERING"
