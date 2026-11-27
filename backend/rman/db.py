import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .models import FrameStatus, JobStatus

SCHEMA_VERSION = 11

_JOB_UPDATE_COLS = {"blend_path", "scene", "frame_start", "frame_end", "blender_id",
                    "output_override", "status", "error", "sort_order",
                    "scenes_json", "file_format", "engine",
                    "owner_id", "rev", "manifest_json", "warnings_json",
                    "rev_origin", "enabled", "approved", "packed_blend_path",
                    "extra_args", "view_layer", "camera", "collections_json",
                    "bundle_id", "output_resolved", "hidden_at", "force_network"}
_FRAME_UPDATE_COLS = {"status", "output_file", "started_at", "finished_at",
                      "node_id", "delivered", "generation"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY,
  blend_path TEXT NOT NULL,
  scene TEXT NOT NULL,
  frame_start INTEGER NOT NULL,
  frame_end INTEGER NOT NULL,
  blender_id TEXT,
  output_override TEXT,
  priority INTEGER NOT NULL DEFAULT 0,  -- мёртвая колонка v1, код не использует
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
  enabled INTEGER NOT NULL DEFAULT 1,
  approved INTEGER NOT NULL DEFAULT 0,
  packed_blend_path TEXT,
  extra_args TEXT,
  view_layer TEXT,        -- NULL = как в файле (этап B, вариант клона)
  camera TEXT,            -- NULL = как в сцене
  collections_json TEXT,  -- NULL = не трогать; [{"name","render"}]
  bundle_id TEXT,         -- NULL = вне связки
  output_resolved TEXT,   -- NULL = токенов не было
  hidden_at REAL,         -- ЛОКАЛЬНОЕ: скрытие чужой DONE на этом ПК
                          -- (спека 2026-07-26); не реплицируется, как
                          -- sort_order/extra_args/packed_blend_path
  force_network INTEGER NOT NULL DEFAULT 0  -- «всё равно рендерить по сети»
                          -- при путевых варнингах (спека 2026-09-21);
                          -- реплицируется — гейт стоит на воркере
);
CREATE TABLE IF NOT EXISTS frames(
  job_id TEXT NOT NULL,
  frame INTEGER NOT NULL,
  status TEXT NOT NULL,
  output_file TEXT,
  started_at REAL,
  finished_at REAL,
  node_id TEXT,
  delivered INTEGER NOT NULL DEFAULT 1,
  generation INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(job_id, frame)
);
CREATE TABLE IF NOT EXISTS claims(
  job_id TEXT NOT NULL, frame INTEGER NOT NULL, node_id TEXT NOT NULL,
  claimed_at REAL NOT NULL, PRIMARY KEY(job_id, frame));
CREATE TABLE IF NOT EXISTS peers(
  node_id TEXT PRIMARY KEY, name TEXT, address TEXT, api_port INTEGER,
  last_seen REAL, status_json TEXT);
CREATE TABLE IF NOT EXISTS deleted_jobs(
  job_id TEXT PRIMARY KEY, deleted_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cache_index(
  sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, last_used REAL NOT NULL);
"""


def _row_to_dict(cursor, row):
    return {d[0]: row[i] for i, d in enumerate(cursor.description)}


def _synth_scenes(scene: str, frame_start: int, frame_end: int) -> list[dict]:
    """Одна-сцена scenes_json для задачи, чья сцена/диапазон уже известны —
    используется и create_job, и backfill'ом миграции v1->v2, чтобы они
    не могли разойтись в форме payload'а."""
    return [{"name": scene, "frame_start": frame_start, "frame_end": frame_end,
             "camera": None, "engine": None, "output_path": "", "file_format": None}]


class Database:
    def __init__(self, path: Path, node_id: str | None = None):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = _row_to_dict
        # соединение общее для потоков (event loop + фоновый анализ + пул FastAPI) —
        # sqlite3-модуль не гарантирует безопасность при одновременных вызовах,
        # поэтому сериализуем доступ блокировкой
        self._lock = threading.RLock()
        self.node_id = node_id
        self._migrate()

    def _migrate(self) -> None:
        with self._lock:
            cols = {r["name"] for r in
                    self.conn.execute("PRAGMA table_info(jobs)").fetchall()}
            # executescript использует CREATE TABLE IF NOT EXISTS — безопасно и для
            # свежей БД (создаёт всё), и для старой (добавляет новые таблицы
            # claims/peers/deleted_jobs, не трогая существующие jobs/frames)
            self.conn.executescript(SCHEMA)
            if cols and "sort_order" not in cols:  # v1 -> v2
                for col in ("sort_order REAL NOT NULL DEFAULT 0", "scenes_json TEXT",
                            "file_format TEXT", "engine TEXT"):
                    self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
                rows = self.conn.execute(
                    "SELECT id, scene, frame_start, frame_end FROM jobs"
                    " ORDER BY priority DESC, created_at ASC").fetchall()
                for i, r in enumerate(rows, start=1):
                    # backfill scenes_json так, чтобы resume_job не принимал
                    # мигрированные v1-задачи за никогда не анализировавшиеся
                    # и не запускал повторный анализ, стирающий прогресс
                    scenes_json = json.dumps(
                        _synth_scenes(r["scene"], r["frame_start"], r["frame_end"]),
                        ensure_ascii=False)
                    self.conn.execute(
                        "UPDATE jobs SET sort_order=?, scenes_json=? WHERE id=?",
                        (float(i), scenes_json, r["id"]))
            if "owner_id" not in cols and cols:  # v1/v2 -> v3
                for col in ("owner_id TEXT", "rev INTEGER NOT NULL DEFAULT 0",
                            "manifest_json TEXT", "warnings_json TEXT"):
                    self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
                for col in ("node_id TEXT", "delivered INTEGER NOT NULL DEFAULT 1"):
                    self.conn.execute(f"ALTER TABLE frames ADD COLUMN {col}")
            if cols and "rev_origin" not in cols:  # independent guard: also
                # backfills already-v3 DBs (rev_origin шёл не в одном релизе с v3)
                self.conn.execute("ALTER TABLE jobs ADD COLUMN rev_origin TEXT")
            if cols and "enabled" not in cols:  # -> v4
                self.conn.execute(
                    "ALTER TABLE jobs ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
                # PAUSED уходит из модели — существующие приостановленные задачи
                # в QUEUED. Только в момент апгрейда v3->v4: иначе бы явно
                # приостановленная задача молча снималась с паузы при каждом
                # рестарте сервера.
                self.conn.execute(
                    "UPDATE jobs SET status='QUEUED' WHERE status='PAUSED'")
            if cols and "approved" not in cols:  # -> v5
                self.conn.execute(
                    "ALTER TABLE jobs ADD COLUMN approved INTEGER NOT NULL DEFAULT 0")
                # грандфазер: задачи, добавленные до фичи апрува, не должны
                # внезапно требовать первого включения — считаем их все уже
                # апрувленными (ровно как enabled=1 у пред-v4 задач)
                self.conn.execute("UPDATE jobs SET approved=1")
            if cols and "packed_blend_path" not in cols:  # -> v6
                # упакованная для сети копия blend (спека автоупаковки);
                # у старых задач её нет — NULL, сеть работает от оригинала
                self.conn.execute(
                    "ALTER TABLE jobs ADD COLUMN packed_blend_path TEXT")
            if cols and "extra_args" not in cols:  # -> v7
                # доп. аргументы командной строки Blender (B7). Поле ЛОКАЛЬНОЕ:
                # в _JOB_COLS (net/replication.py) НЕ добавляется — иначе чужой
                # хост в LAN мог бы подменить аргументы нашей задачи, пока B11
                # (подпись межузловых запросов) не сделан
                self.conn.execute("ALTER TABLE jobs ADD COLUMN extra_args TEXT")
            if cols and "view_layer" not in cols:  # -> v8
                # вариантные поля клонов (этап B, спека «Схема БД v8»):
                # view_layer/camera/collections_json — выбор слоя/камеры/
                # коллекций для рендера, bundle_id — связка клонов,
                # output_resolved — раскрытый путь вывода. Это ДАННЫЕ задачи
                # (не код), поэтому все пять — и здесь, и в _JOB_COLS
                # (net/replication.py): воркер обязан их видеть, иначе
                # отрендерит не тот слой/камеру — порча вывода. В отличие от
                # extra_args (этап A) — там был код (аргументы командной
                # строки Blender), поэтому он остался локальным. Правило
                # этапа: данные реплицируются, код — никогда
                for col in ("view_layer TEXT", "camera TEXT",
                            "collections_json TEXT", "bundle_id TEXT",
                            "output_resolved TEXT"):
                    self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
            if cols and "hidden_at" not in cols:  # -> v9
                # локальное скрытие чужих DONE (спека 2026-07-26)
                self.conn.execute("ALTER TABLE jobs ADD COLUMN hidden_at REAL")
            if cols and "force_network" not in cols:  # -> v10
                # галочка «всё равно рендерить по сети» (спека 2026-09-21):
                # ДАННЫЕ, реплицируются — планировщик воркера проверяет флаг
                # у своей копии задачи
                self.conn.execute(
                    "ALTER TABLE jobs ADD COLUMN force_network "
                    "INTEGER NOT NULL DEFAULT 0")
            frame_cols = {r["name"] for r in
                          self.conn.execute("PRAGMA table_info(frames)").fetchall()}
            if "generation" not in frame_cols:  # -> v11
                # Сброс потерянного кадра должен переживать старые снапшоты DONE.
                self.conn.execute(
                    "ALTER TABLE frames ADD COLUMN generation INTEGER NOT NULL DEFAULT 0")
            self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.conn.commit()

    def _next_sort_order(self) -> float:
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) + 1 AS s FROM jobs").fetchone()
            return float(row["s"])

    def set_sort_order(self, job_id, value: float) -> None:
        # порядок очереди ЛОКАЛЬНЫЙ: не bump'аем rev и не реплицируем
        with self._lock:
            self.conn.execute("UPDATE jobs SET sort_order=? WHERE id=?",
                              (float(value), job_id))
            self.conn.commit()

    def set_hidden_at(self, job_id, value: float | None) -> None:
        # скрытие чужой DONE ЛОКАЛЬНОЕ (спека 2026-07-26): сырой UPDATE по
        # образцу set_sort_order — bump rev тут не нужен и опасен (это была
        # бы правка чужой задачи и война ревизий с её настоящим владельцем)
        with self._lock:
            self.conn.execute("UPDATE jobs SET hidden_at=? WHERE id=?",
                              (value, job_id))
            self.conn.commit()

    def create_job(self, blend_path, scene, frame_start, frame_end,
                   blender_id=None, output_override=None, enabled: int = 1) -> dict:
        # enabled=0 (B5-фикс): даёт вызывающему создать строку QUEUED, но ещё
        # не планируемую run_loop'ом — окно между этой вставкой и последующим
        # дозаполнением полей (view_layer/camera/scenes_json/...) иначе
        # ловится _next_job (своя QUEUED-задача берётся без гейтов по
        # манифесту/варнингам) и рендерится наполовину собранной. Существующие
        # вызовы (add_job и т.п.) не передают этот kwarg — поведение то же.
        with self._lock:
            job_id = uuid.uuid4().hex
            # сцена уже известна на момент создания — считаем задачу проанализированной,
            # чтобы resume_job не запускал повторный анализ для неё
            scenes_json = json.dumps(
                _synth_scenes(scene, frame_start, frame_end), ensure_ascii=False)
            self.conn.execute(
                "INSERT INTO jobs(id, blend_path, scene, frame_start, frame_end,"
                " blender_id, output_override, status, error, created_at, sort_order,"
                " scenes_json, enabled)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, blend_path, scene, frame_start, frame_end, blender_id,
                 output_override, JobStatus.QUEUED.value, None, time.time(),
                 self._next_sort_order(), scenes_json, enabled))
            self.conn.executemany(
                "INSERT INTO frames(job_id, frame, status) VALUES(?,?,?)",
                [(job_id, f, FrameStatus.PENDING.value)
                 for f in range(frame_start, frame_end + 1)],
            )
            self.conn.commit()
            return self.get_job(job_id)

    def create_job_analyzing(self, blend_path) -> dict:
        with self._lock:
            job_id = uuid.uuid4().hex
            self.conn.execute(
                "INSERT INTO jobs(id, blend_path, scene, frame_start, frame_end,"
                " blender_id, output_override, status, error, created_at, sort_order,"
                " enabled)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, blend_path, "", 0, 0, None, None,
                 JobStatus.ANALYZING.value, None, time.time(), self._next_sort_order(),
                 0))
            self.conn.commit()
            return self.get_job(job_id)

    def replace_frames(self, job_id, frame_start, frame_end) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM frames WHERE job_id=?", (job_id,))
            self.conn.executemany(
                "INSERT INTO frames(job_id, frame, status) VALUES(?,?,?)",
                [(job_id, f, FrameStatus.PENDING.value)
                 for f in range(frame_start, frame_end + 1)])
            self.conn.commit()

    def get_job(self, job_id) -> dict | None:
        with self._lock:
            cur = self.conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,))
            return cur.fetchone()

    def list_jobs(self) -> list[dict]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM jobs ORDER BY sort_order ASC, created_at ASC")
            return cur.fetchall()

    def update_job(self, job_id, _from_network=False, **fields) -> None:
        if not fields:
            return
        unknown = set(fields) - _JOB_UPDATE_COLS
        if unknown:
            raise ValueError(f"invalid job fields: {sorted(unknown)}")
        with self._lock:
            cols = ", ".join(f"{k}=?" for k in fields)
            params = list(fields.values())
            if not _from_network and "rev" not in fields:
                # локальная правка: и bump rev, и штамп её происхождения —
                # нужны вместе, чтобы конфликт при равном rev решался
                # детерминированно (rev, rev_origin) на всех репликах
                cols += ", rev = rev + 1, rev_origin = ?"
                params.append(self.node_id)
            self.conn.execute(f"UPDATE jobs SET {cols} WHERE id=?",
                              (*params, job_id))
            self.conn.commit()

    def delete_job(self, job_id) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM frames WHERE job_id=?", (job_id,))
            self.conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            self.conn.commit()

    def backfill_owner(self, node_id: str) -> None:
        # без bump rev: это локальная инициализация, не правка
        with self._lock:
            self.conn.execute(
                "UPDATE jobs SET owner_id=? WHERE owner_id IS NULL", (node_id,))
            self.conn.commit()

    def tombstone(self, job_id) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO deleted_jobs VALUES(?, ?)",
                (job_id, time.time()))
            self.conn.execute("DELETE FROM frames WHERE job_id=?", (job_id,))
            self.conn.execute("DELETE FROM claims WHERE job_id=?", (job_id,))
            self.conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            self.conn.commit()

    def is_tombstoned(self, job_id) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM deleted_jobs WHERE job_id=?", (job_id,)).fetchone()
            return row is not None

    def tombstones(self) -> list[dict]:
        with self._lock:
            cur = self.conn.execute("SELECT * FROM deleted_jobs")
            return cur.fetchall()

    def insert_job_row(self, job: dict) -> None:
        # полная строка jobs (например, из репликационного события) —
        # кадры не создаются, они приходят отдельными frame_update-событиями
        with self._lock:
            cols = ("id", "blend_path", "scene", "frame_start", "frame_end",
                    "blender_id", "output_override", "status", "error",
                    "created_at", "sort_order", "scenes_json", "file_format",
                    "engine", "owner_id", "rev", "manifest_json", "warnings_json",
                    "rev_origin", "enabled", "approved", "view_layer", "camera",
                    "collections_json", "bundle_id", "output_resolved",
                    "force_network")
            row = dict(job)
            if row.get("sort_order") is None:
                # sort_order не реплицируется (Stage 2D) — чужая задача садится
                # в конец ЛОКАЛЬНОЙ очереди этого узла
                row["sort_order"] = self._next_sort_order()
            if row.get("enabled") is None:
                row["enabled"] = 1
            if row.get("approved") is None:
                # грандфазер чужой строки без поля (практически не встречается —
                # approved реплицируется вместе со всем остальным; тот же
                # принцип, что и enabled выше)
                row["approved"] = 1
            if row.get("force_network") is None:
                # старый узел без поля v10 прислал строку без флага — колонка
                # NOT NULL, подставляем дефолт «не форсировать»
                row["force_network"] = 0
            placeholders = ",".join("?" for _ in cols)
            self.conn.execute(
                f"INSERT INTO jobs({','.join(cols)}) VALUES({placeholders})",
                tuple(row.get(c) for c in cols))
            self.conn.commit()

    def upsert_claim(self, job_id, frame, node_id, claimed_at) -> bool:
        with self._lock:
            self.conn.execute(
                "INSERT INTO claims VALUES(?,?,?,?) ON CONFLICT(job_id, frame)"
                " DO UPDATE SET node_id=excluded.node_id,"
                " claimed_at=excluded.claimed_at",
                (job_id, frame, node_id, claimed_at))
            self.conn.commit()
            return True

    def claims(self, job_id) -> list[dict]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM claims WHERE job_id=?", (job_id,))
            return cur.fetchall()

    def drop_claims_of(self, node_id) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM claims WHERE node_id=?", (node_id,))
            self.conn.commit()

    def drop_expired_claims(self, older_than: float) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM claims WHERE claimed_at < ?", (older_than,))
            self.conn.commit()

    def upsert_peer(self, node_id, name, address, api_port, last_seen,
                    status_json) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO peers VALUES(?,?,?,?,?,?)",
                (node_id, name, address, api_port, last_seen, status_json))
            self.conn.commit()

    def purge_stale(self, peers_older_than_s: float,
                    tombstones_older_than_s: float) -> dict:
        """Чистка вечно растущих таблиц (зовётся на старте).

        `peers` и `deleted_jobs` не чистились никогда: каждый когда-либо
        виденный узел висел в «Воркерах» вечно, а каждая удалённая задача
        оставалась в tombstone навсегда И ехала в КАЖДОМ снапшоте
        анти-энтропии. Осознанный риск: узел, пролежавший офлайн дольше
        `tombstones_older_than_s`, при возвращении воскресит задачу, чей
        tombstone мы вычистили."""
        now = time.time()
        with self._lock:
            peers = self.conn.execute(
                "DELETE FROM peers WHERE last_seen < ?",
                (now - peers_older_than_s,)).rowcount
            tombstones = self.conn.execute(
                "DELETE FROM deleted_jobs WHERE deleted_at < ?",
                (now - tombstones_older_than_s,)).rowcount
            self.conn.commit()
            return {"peers": peers, "tombstones": tombstones}

    def peers(self) -> list[dict]:
        with self._lock:
            cur = self.conn.execute("SELECT * FROM peers ORDER BY name")
            return cur.fetchall()

    def frames(self, job_id) -> list[dict]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM frames WHERE job_id=? ORDER BY frame", (job_id,))
            return cur.fetchall()

    def get_frame(self, job_id, frame) -> dict | None:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM frames WHERE job_id=? AND frame=?",
                (job_id, frame)).fetchone()

    def start_frame_if_not_done(self, job_id, frame, generation=0, **fields) -> bool:
        """Не начинаем кадр, который завершён или сброшен после выбора прохода."""
        unknown = set(fields) - _FRAME_UPDATE_COLS
        if unknown:
            raise ValueError(f"invalid frame fields: {sorted(unknown)}")
        fields = {key: value for key, value in fields.items() if key != "generation"}
        fields["status"] = FrameStatus.RENDERING.value
        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO frames(job_id, frame, status) VALUES(?,?,?)",
                (job_id, frame, FrameStatus.PENDING.value))
            cols = ", ".join(f"{key}=?" for key in fields)
            cur = self.conn.execute(
                f"UPDATE frames SET {cols} WHERE job_id=? AND frame=?"
                " AND status != ? AND generation=?",
                (*fields.values(), job_id, frame, FrameStatus.DONE.value, generation))
            self.conn.commit()
            return cur.rowcount > 0

    def update_frame(self, job_id, frame, **fields) -> None:
        if not fields:
            return
        unknown = set(fields) - _FRAME_UPDATE_COLS
        if unknown:
            raise ValueError(f"invalid frame fields: {sorted(unknown)}")
        with self._lock:
            # реплики узнают о кадрах только из frame_update-событий — если
            # строки ещё нет, создаём её (не мешает локальным потокам: у них
            # кадр уже создан replace_frames, INSERT OR IGNORE тогда не сработает)
            self.conn.execute(
                "INSERT OR IGNORE INTO frames(job_id, frame, status) VALUES(?,?,?)",
                (job_id, frame, fields.get("status", "PENDING")))
            cols = ", ".join(f"{k}=?" for k in fields)
            self.conn.execute(
                f"UPDATE frames SET {cols} WHERE job_id=? AND frame=?",
                (*fields.values(), job_id, frame))
            self.conn.commit()

    def apply_frame_update(self, job_id, frame, **fields) -> bool:
        """Атомарное слияние сетевого прогресса: DONE сохраняется до нового
        поколения, которое владелец создаёт при восстановлении потерянного кадра.
        Узлы без generation считаются поколением 0."""
        if not fields:
            return False
        unknown = set(fields) - _FRAME_UPDATE_COLS
        if unknown:
            raise ValueError(f"invalid frame fields: {sorted(unknown)}")
        incoming = dict(fields)
        generation = incoming.get("generation") or 0
        incoming["generation"] = generation
        with self._lock:
            current = self.conn.execute(
                "SELECT * FROM frames WHERE job_id=? AND frame=?",
                (job_id, frame)).fetchone()
            if current is not None:
                if generation < current["generation"]:
                    return False
                if (generation == current["generation"] and
                        current["status"] == FrameStatus.DONE.value):
                    if incoming.get("status", current["status"]) != FrameStatus.DONE.value:
                        return False
                    incoming["delivered"] = max(current["delivered"],
                                                incoming.get("delivered") or 0)
                    # Чужой временный путь не заменяет уже полученный локальный
                    # файл. Его происхождение сохраняем для своего/owner-результата.
                    try:
                        have_file = bool(current["output_file"] and
                                         Path(current["output_file"]).is_file() and
                                         Path(current["output_file"]).stat().st_size > 0)
                    except OSError:
                        have_file = False
                    if have_file:
                        incoming["output_file"] = current["output_file"]
                        job = self.get_job(job_id)
                        owner_id = job["owner_id"] if job else None
                        if ((current["node_id"] is not None and
                             current["node_id"] in (self.node_id, owner_id)) or
                                (current["node_id"] is None and self.node_id is not None
                                 and owner_id == self.node_id)):
                            for key in ("node_id", "started_at", "finished_at"):
                                incoming[key] = current[key]
            if current is not None and all(current[key] == value
                                           for key, value in incoming.items()):
                return False
            self.update_frame(job_id, frame, **incoming)
            return True

    def mark_frame_done_if_not(self, job_id, frame, expected_generation=None, **fields) -> bool:
        """Атомарная (под тем же локом, что и все остальные операции) правка
        кадра, применяемая, только если он ЕЩЁ не DONE — гейт против гонки
        двух почти одновременных доставок одного кадра (спека §7: владелец
        принимает первый файл, дубль отбрасывает). Возвращает True, если
        именно этот вызов застолбил кадр (rowcount>0 conditional UPDATE)."""
        if not fields:
            return False
        unknown = set(fields) - _FRAME_UPDATE_COLS
        if unknown:
            raise ValueError(f"invalid frame fields: {sorted(unknown)}")
        with self._lock:
            # строка может отсутствовать (реплика ещё не слышала про этот
            # кадр) — гарантированно заводим её как PENDING, чтобы условный
            # UPDATE ниже нашёл её именно "ещё не DONE" и применил fields
            self.conn.execute(
                "INSERT OR IGNORE INTO frames(job_id, frame, status) VALUES(?,?,?)",
                (job_id, frame, FrameStatus.PENDING.value))
            cols = ", ".join(f"{k}=?" for k in fields)
            generation_gate = " AND generation=?" if expected_generation is not None else ""
            generation_args = (expected_generation,) if expected_generation is not None else ()
            cur = self.conn.execute(
                f"UPDATE frames SET {cols} WHERE job_id=? AND frame=?"
                f" AND status != ?{generation_gate}",
                (*fields.values(), job_id, frame, FrameStatus.DONE.value, *generation_args))
            self.conn.commit()
            return cur.rowcount > 0

    def reset_frame_if_done(self, job_id, frame, **fields) -> bool:
        """Условный откат кадра из DONE (гейт против гонки с параллельной
        доставкой/рендером того же кадра): применяет fields, ТОЛЬКО если кадр
        всё ещё DONE. Возвращает True, если именно этот вызов откатил кадр —
        симметрично mark_frame_done_if_not, но в обратную сторону."""
        if not fields:
            return False
        unknown = set(fields) - _FRAME_UPDATE_COLS
        if unknown:
            raise ValueError(f"invalid frame fields: {sorted(unknown)}")
        # Поколение определяет локальный атомарный сброс, не вызывающая сторона.
        fields = {key: value for key, value in fields.items() if key != "generation"}
        if not fields:
            return False
        with self._lock:
            cols = ", ".join(f"{k}=?" for k in fields)
            cur = self.conn.execute(
                f"UPDATE frames SET {cols}, generation=generation+1"
                " WHERE job_id=? AND frame=? AND status=?",
                (*fields.values(), job_id, frame, FrameStatus.DONE.value))
            if cur.rowcount:
                # Старый клейм относится к завершённому проходу. Живой
                # воркер может давно рендерить другую задачу.
                self.conn.execute("DELETE FROM claims WHERE job_id=? AND frame=?",
                                  (job_id, frame))
            self.conn.commit()
            return cur.rowcount > 0

    def frame_counts(self, job_id) -> dict:
        with self._lock:
            cur = self.conn.execute(
                "SELECT status, COUNT(*) AS n, SUM(delivered=0) AS undelivered "
                "FROM frames WHERE job_id=? GROUP BY status",
                (job_id,))
            rows = cur.fetchall()
            by = {r["status"]: r["n"] for r in rows}
            return {
                "total": sum(by.values()),
                "done": by.get(FrameStatus.DONE.value, 0),
                "failed": by.get(FrameStatus.FAILED.value, 0),
                "awaiting_delivery": next((r["undelivered"] for r in rows
                                           if r["status"] == FrameStatus.DONE.value), 0),
            }

    def first_pending_frame(self, job_id) -> int | None:
        with self._lock:
            cur = self.conn.execute(
                "SELECT MIN(frame) AS f FROM frames WHERE job_id=? AND status=?",
                (job_id, FrameStatus.PENDING.value))
            row = cur.fetchone()
            return row["f"] if row else None

    def avg_frame_seconds(self, job_id) -> float | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT AVG(finished_at - started_at) AS a FROM frames"
                " WHERE job_id=? AND status=? AND started_at IS NOT NULL"
                " AND finished_at IS NOT NULL",
                (job_id, FrameStatus.DONE.value)).fetchone()
            return row["a"]

    def render_started_at(self, job_id) -> float | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT MIN(started_at) AS s FROM frames WHERE job_id=?",
                (job_id,)).fetchone()
            return row["s"]

    def last_done_frame(self, job_id) -> dict | None:
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM frames WHERE job_id=? AND status=?"
                " AND output_file IS NOT NULL ORDER BY frame DESC LIMIT 1",
                (job_id, FrameStatus.DONE.value))
            return cur.fetchone()

    def cache_upsert(self, sha256, size, last_used) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO cache_index(sha256, size, last_used) VALUES(?,?,?)"
                " ON CONFLICT(sha256) DO UPDATE SET size=excluded.size,"
                " last_used=excluded.last_used",
                (sha256, size, last_used))
            self.conn.commit()

    def cache_touch(self, sha256, last_used) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE cache_index SET last_used=? WHERE sha256=?",
                (last_used, sha256))
            self.conn.commit()

    def cache_entries(self) -> list[dict]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM cache_index ORDER BY last_used ASC")
            return cur.fetchall()

    def cache_delete(self, sha256) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM cache_index WHERE sha256=?", (sha256,))
            self.conn.commit()
