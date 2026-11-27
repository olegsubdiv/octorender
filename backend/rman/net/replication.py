"""Репликация очереди: чистые функции над Database (спека этапа 2, §3).

Правила: конфликт решается по (rev, rev_origin) — побеждает больший rev;
при равенстве rev побеждает меньший rev_origin (тот же принцип, что и у
клеймов: «меньший node_id побеждает»); при равенстве обоих изменений нет
(событие уже применено — идемпотентность). Клейм: побеждает меньший node_id.
Удаление — tombstone, воскрешение блокируется.
"""

_JOB_COLS = ("id", "blend_path", "scene", "frame_start", "frame_end",
             "blender_id", "output_override", "status", "error", "created_at",
             "scenes_json", "file_format", "engine",
             "owner_id", "rev", "manifest_json", "warnings_json", "rev_origin",
             "enabled", "approved",
             # этап B: ДАННЫЕ задачи (не код) — воркер обязан их видеть,
             # иначе отрендерит не тот слой/камеру. extra_args (код,
             # аргументы командной строки) сюда сознательно не входит —
             # решение этапа A, остаётся локальным
             "view_layer", "camera", "collections_json", "bundle_id",
             "output_resolved",
             # спека 2026-09-21: флаг «всё равно по сети» — данные, воркер
             # проверяет его в своём _next_job
             "force_network")
_FRAME_FIELDS = ("status", "output_file", "started_at", "finished_at",
                 "node_id", "delivered", "generation")


def job_event(job_row: dict) -> dict:
    return {"type": "job_upsert",
            "job": {k: job_row.get(k) for k in _JOB_COLS}}


def delete_event(job_id: str) -> dict:
    return {"type": "job_delete", "job_id": job_id}


def claim_event(job_id: str, frame: int, node_id: str, claimed_at: float) -> dict:
    return {"type": "claim", "job_id": job_id, "frame": frame,
            "node_id": node_id, "claimed_at": claimed_at}


def frame_event(job_id: str, frame: int, fields: dict) -> dict:
    return {"type": "frame_update", "job_id": job_id, "frame": frame,
            "fields": {k: v for k, v in fields.items() if k in _FRAME_FIELDS}}


def _apply_job_upsert(db, job: dict) -> bool:
    if db.is_tombstoned(job["id"]):
        return False
    local = db.get_job(job["id"])
    if local is None:
        db.insert_job_row(job)
        return True
    owner = local["owner_id"]
    if (owner is not None and local["status"] == "DONE"
            and (local["rev_origin"] == owner or db.node_id == owner)
            and job["status"] == "RENDERING" and job.get("rev_origin") != owner):
        return False  # запоздалый старт воркера не открывает завершённую владельцем задачу
    key_in = (job["rev"], job.get("rev_origin") or "")
    key_loc = (local["rev"], local.get("rev_origin") or "")
    wins = key_in[0] > key_loc[0] or (
        key_in[0] == key_loc[0] and key_in[1] < key_loc[1])
    if not wins:
        return False  # проигрыш или тот же снимок — идемпотентность
    # created_at — неизменяемая метка создания, не входит в _JOB_UPDATE_COLS
    # Database (update_job её бы отверг как "invalid job field")
    fields = {k: job.get(k) for k in _JOB_COLS if k not in ("id", "created_at")}
    if fields.get("force_network") is None:
        # узел старой версии (до v10) прислал строку без флага — колонка
        # NOT NULL, считаем «не форсировать»
        fields["force_network"] = 0
    # автовозврат скрытой (спека 2026-07-26): владелец вернул задачу в работу
    # (retry / правка диапазона) — локальное скрытие снимается, задача снова
    # видна на этом узле
    if job.get("status") != "DONE" and local.get("hidden_at") is not None:
        fields["hidden_at"] = None
    db.update_job(job["id"], _from_network=True, **fields)
    return True


def apply_event(db, event: dict) -> bool:
    t = event["type"]
    if t == "job_upsert":
        with db._lock:
            return _apply_job_upsert(db, event["job"])
    if t == "job_delete":
        if db.is_tombstoned(event["job_id"]):
            return False
        db.tombstone(event["job_id"])
        return True
    if t == "claim":
        existing = {c["frame"]: c for c in db.claims(event["job_id"])}
        cur = existing.get(event["frame"])
        if cur and cur["node_id"] < event["node_id"]:
            return False
        if (cur and cur["node_id"] == event["node_id"]
                and cur["claimed_at"] == event["claimed_at"]):
            return False
        db.upsert_claim(event["job_id"], event["frame"],
                        event["node_id"], event["claimed_at"])
        return True
    if t == "frame_update":
        if db.get_job(event["job_id"]) is None:
            return False
        return db.apply_frame_update(event["job_id"], event["frame"], **event["fields"])
    return False


def snapshot(db) -> dict:
    jobs = db.list_jobs()
    return {
        "jobs": [job_event(j)["job"] for j in jobs],
        "frames": [{"job_id": j["id"], "frame": f["frame"],
                    "fields": {k: f.get(k) for k in _FRAME_FIELDS}}
                   for j in jobs for f in db.frames(j["id"])],
        "claims": [c for j in jobs for c in db.claims(j["id"])],
        "tombstones": db.tombstones(),
    }


def merge_snapshot(db, snap: dict) -> int:
    changed = 0
    for t in snap.get("tombstones", []):
        changed += apply_event(db, delete_event(t["job_id"]))
    for job in snap.get("jobs", []):
        changed += apply_event(db, {"type": "job_upsert", "job": job})
    for fr in snap.get("frames", []):
        changed += apply_event(db, {"type": "frame_update", **fr})
    for c in snap.get("claims", []):
        changed += apply_event(db, claim_event(
            c["job_id"], c["frame"], c["node_id"], c["claimed_at"]))
    return changed
