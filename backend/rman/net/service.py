import logging
import threading

from ..applog import log
from . import replication


class NetworkService:
    def __init__(self, db, qm, node_id, transport=None, claims=None,
                 online=lambda: True):
        self.db = db
        self.qm = qm
        self.node_id = node_id
        self.transport = transport
        self.claims = claims  # ClaimsRuntime | None — проставляется при wiring (api.build_app)
        self.online = online  # локальный режим (офлайн) — свои правки в сеть не уходят
        self._applying = threading.local()

    def attach(self) -> None:
        self.db.backfill_owner(self.node_id)
        self.qm.bus.subscribe(self._on_local_event)

    def _on_local_event(self, event: dict) -> None:
        if getattr(self._applying, "on", False) or self.transport is None:
            return
        if not self.online():
            return  # локальный режим — свои правки в сеть не уходят
        if event.get("type") == "job_update":
            row = self.db.get_job(event["job"]["id"])
            if row is not None:
                self.transport.broadcast(replication.job_event(row))
        elif event.get("type") == "job_deleted":
            self.transport.broadcast(replication.delete_event(event["job_id"]))
        elif event.get("type") == "frame_repl":
            fields = dict(event["fields"])
            row = self.db.get_frame(event["job_id"], event["frame"])
            if row is not None:
                fields.setdefault("generation", row["generation"])
            self.transport.broadcast(replication.frame_event(
                event["job_id"], event["frame"], fields))
        elif event.get("type") == "claim_repl":
            self.transport.broadcast(replication.claim_event(
                event["job_id"], event["frame"], event["node_id"],
                event["claimed_at"]))

    def handle_remote_event(self, event: dict) -> None:
        self._applying.on = True
        try:
            old = None
            if event.get("type") == "job_upsert":
                old = self.db.get_job(event["job"]["id"])
            applied = replication.apply_event(self.db, event)
            if log.isEnabledFor(logging.DEBUG):
                j = event.get("job") or {}
                log.debug("репликация %s %s rev=%s status=%s -> %s",
                          event.get("type"),
                          str(event.get("job_id") or j.get("id") or "")[:8],
                          j.get("rev"), j.get("status"),
                          "принято" if applied else "отвергнуто")
            if applied:
                self._maybe_reset_frames(event, old)
                self._maybe_stop_if_disabled(event, old)
                self._echo_to_ui(event)
        finally:
            self._applying.on = False

    def _maybe_stop_if_disabled(self, event: dict, old: dict | None) -> None:
        # чужая правка сняла «выполнять» с задачи, которую МЫ сейчас рендерим —
        # немедленный локальный стоп (кадр сохраняется в finally _run_job)
        if event.get("type") != "job_upsert":
            return
        job_id = event["job"]["id"]
        new = self.db.get_job(job_id)
        if new is None or new["enabled"]:
            return
        if (old is None or old["enabled"]) and job_id == self.qm._active_job_id:
            self.qm._pause_requested = True
            if self.qm._active_runner:
                self.qm._active_runner.kill()

    def _maybe_reset_frames(self, event: dict, old: dict | None) -> None:
        # правка сцены/диапазона задачи, применённая с другого узла, должна
        # сбросить кадры так же детерминированно, как это делает edit_job
        # локально (спека этапа 2, критический фикс #1) — иначе реплики
        # расходятся: у владельца кадры пересозданы, у остальных — нет
        if event.get("type") != "job_upsert" or old is None:
            return
        job_id = event["job"]["id"]
        new = self.db.get_job(job_id)
        if new is None:
            return
        self._reset_frames_if_range_changed(job_id, old, new)

    def _reset_frames_if_range_changed(self, job_id: str, old: dict | None,
                                       new: dict | None) -> bool:
        # общий диф scene/frame_start/frame_end «до» и «после» — используется
        # и для точечных remote-событий (_maybe_reset_frames), и для снапшота
        # (sync_with): в обоих случаях чужая правка диапазона должна детерминированно
        # пересоздать кадры, иначе реплики расходятся в прогрессе рендера.
        # Возвращает True, если кадры были пересозданы (sync_with использует
        # это, чтобы понять, для каких задач нужно повторно применить кадры
        # из того же снапшота — иначе co-delivered прогресс был бы затёрт).
        if old is None or new is None:
            return False
        if any(old[k] != new[k] for k in ("scene", "frame_start", "frame_end")):
            self.db.replace_frames(job_id, new["frame_start"], new["frame_end"])
            self.qm._clear_previews(job_id)
            return True
        return False

    def _on_job_removed(self, job_id) -> None:
        # общая зачистка при исчезновении задачи — и от живого удалённого
        # удаления (_echo_to_ui), и от tombstone, обнаруженного лечением
        # снапшотом (sync_with): активный рендер этой задачи на этом узле
        # надо остановить, иначе он продолжит рендерить то, чего уже ни у
        # кого нет
        if job_id == self.qm._active_job_id:
            self.qm._cancel_requested = True
            if self.qm._active_runner:
                self.qm._active_runner.kill()
        self.qm._clear_previews(job_id)
        self.qm.bus.emit({"type": "job_deleted", "job_id": job_id})

    def _echo_to_ui(self, event: dict) -> None:
        t = event.get("type")
        if t == "job_upsert":
            self.qm._emit_job(event["job"]["id"])
        elif t == "job_delete":
            self._on_job_removed(event["job_id"])
        elif t == "frame_update":
            if self.claims is not None:
                self.claims.reconcile_render(event["job_id"])
            self.qm._emit_job(event["job_id"])
        elif t == "claim":
            if self.claims is not None:
                self.claims.on_remote_claim(event)

    def sync_with(self, peer: dict) -> int:
        snap = self.transport.fetch_snapshot(peer) if self.transport else None
        if not snap:
            log.debug("снапшот от %s не получен", peer.get("address"))
            return 0
        log.debug("снапшот от %s: %d задач, %d кадров", peer.get("address"),
                  len(snap.get("jobs", [])), len(snap.get("frames", [])))
        self._applying.on = True
        try:
            # срез до merge — чтобы после узнать, у каких задач поменялся
            # диапазон (лечим кадры) и какие пропали (стали tombstone, пока
            # мы были офлайн — иначе UI никогда не узнает об удалении)
            pre = {j["id"]: j for j in self.db.list_jobs()}
            changed = replication.merge_snapshot(self.db, snap)
            if changed > 0:
                # late-joiner / anti-entropy: UI не подписана на снапшоты,
                # только на события — без явного re-emit слитые задачи не
                # появятся на экране до следующей локальной мутации
                reset_job_ids = set()
                for job in snap.get("jobs", []):
                    job_id = job["id"]
                    new = self.db.get_job(job_id)
                    if new is not None:
                        if self._reset_frames_if_range_changed(
                                job_id, pre.get(job_id), new):
                            reset_job_ids.add(job_id)
                    self.qm._emit_job(job_id)
                if reset_job_ids:
                    # Critical-adjacent #1: replace_frames выше сбросил ВСЕ
                    # кадры затронутых задач в PENDING, включая те, что этот
                    # же снапшот только что доставил как DONE — повторно
                    # применяем кадры снапшота поверх сброса, иначе прогресс,
                    # co-delivered в этом же снапшоте, теряется
                    for fr in snap.get("frames", []):
                        if fr["job_id"] in reset_job_ids:
                            replication.apply_event(
                                self.db, {"type": "frame_update", **fr})
                    for job_id in reset_job_ids:
                        self.qm._emit_job(job_id)
                for job_id in pre:
                    if self.db.get_job(job_id) is None:
                        self._on_job_removed(job_id)
            # Снапшот мог принести пропущенные DONE и claims без живых
            # событий. Согласуем именно слитую БД, а не устаревший payload.
            if self.claims is not None:
                self.claims.reconcile_render()
            return changed
        finally:
            self._applying.on = False

    def local_snapshot(self) -> dict:
        return replication.snapshot(self.db)
