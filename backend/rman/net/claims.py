import threading
import time

from ..applog import log

# TTL по умолчанию совпадает с config.DEFAULT_SETTINGS["claim_ttl_s"] — держим
# отдельной константой, чтобы claims.py не тянул зависимость на config
DEFAULT_TTL_S = 60
DEFAULT_SWEEP_INTERVAL_S = 5.0


class ClaimsRuntime:
    """Клеймы кадров + цифровые плейсхолдеры активного рендера (спека этапа 2,
    §4): узел, начавший кадр, «застолбляет» его для остальных (claims-таблица,
    реплицируется через bus/NetworkService), и если чужой клейм обгоняет наш
    собственный прогресс — пишет плейсхолдер, чтобы наш Blender (skip-existing)
    пропустил уже занятый кадр. Протухшие клеймы мёртвых узлов освобождаются
    независимым фоновым потоком (start()/stop()) — НЕ завязанным на run_loop
    очереди, иначе свип не срабатывал бы во время активного рендера (когда
    как раз и нужен: чужие мёртвые клеймы впереди нашего курсора должны
    освобождаться, иначе мы бессмысленно пропускаем кадр, который на самом
    деле никто не рендерит)."""

    def __init__(self, db, node_id, bus, ttl_s: float = DEFAULT_TTL_S,
                sweep_interval: float = DEFAULT_SWEEP_INTERVAL_S):
        self.peer_allowed = lambda nid: True
        self.db = db
        self.node_id = node_id
        self.bus = bus
        self.ttl_s = ttl_s
        self.sweep_interval = sweep_interval
        self._active_job_id = None
        self._writer = None
        self._current_frame_provider = None
        self._placeholder_remover = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._sweep_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def _sweep_loop(self) -> None:
        while not self._stop.wait(self.sweep_interval):
            try:
                self.sweep(time.time())
            except Exception:
                # фоновый поток не должен умирать от единичной ошибки
                log.warning("свип клеймов упал", exc_info=True)

    def register_render(self, job_id, writer, current_frame_provider,
                        placeholder_remover=None) -> None:
        self._active_job_id = job_id
        self._writer = writer
        self._current_frame_provider = current_frame_provider
        self._placeholder_remover = placeholder_remover

    def unregister_render(self) -> None:
        self._active_job_id = None
        self._writer = None
        self._current_frame_provider = None
        self._placeholder_remover = None

    def local_claim(self, job_id, frame) -> None:
        claimed_at = time.time()
        self.db.upsert_claim(job_id, frame, self.node_id, claimed_at)
        self.bus.emit({"type": "claim_repl", "job_id": job_id, "frame": frame,
                       "node_id": self.node_id, "claimed_at": claimed_at})

    def on_remote_claim(self, event: dict) -> None:
        # применённый чужой клейм активной задачи: если чужой узел ушёл
        # дальше нашего текущего кадра — пишем плейсхолдер, чтобы наш рендер,
        # дойдя до этого кадра, его пропустил (skip-existing). Кадр текущий
        # или уже пройденный — не трогаем: он либо уже наш (рендерится),
        # либо конфликт (оба начали) разрулит владелец дублем при доставке.
        if self._active_job_id is None or self._writer is None:
            return
        if not self.peer_allowed(event.get("node_id")):
            return
        if event.get("job_id") != self._active_job_id:
            return
        current = (self._current_frame_provider()
                  if self._current_frame_provider else None)
        frame = event["frame"]
        if current is None or frame > current:
            self._writer(frame)

    def reconcile_render(self, job_id=None) -> None:
        """Донести итоговую БД до уже запущенного Blender (включая снапшоты).

        Заглушки нужны и для готовых кадров: у воркера самого изображения
        может не быть. Текущий кадр уже прошёл проверку Blender на диске,
        поэтому его и пройденные кадры здесь не трогаем.
        """
        active = self._active_job_id
        writer = self._writer
        remover = self._placeholder_remover
        if active is None or writer is None or job_id not in (None, active):
            return
        current = (self._current_frame_provider()
                   if self._current_frame_provider else None)
        claimed = self.claimed_frames(active)
        for row in self.db.frames(active):
            frame = row["frame"]
            if current is not None and frame <= current:
                continue
            if row["status"] == "DONE" or frame in claimed:
                writer(frame)
            elif row["status"] == "PENDING" and remover is not None:
                remover(frame)

    def sweep(self, now: float) -> list[tuple[str, int]]:
        peers = {p["node_id"]: p for p in self.db.peers()}
        jobs = self.db.list_jobs()
        all_claims = [(job["id"], c) for job in jobs for c in self.db.claims(job["id"])]

        dead_nodes: set[str] = set()
        for node_id, p in peers.items():
            if node_id == self.node_id:
                continue
            if not self.peer_allowed(node_id) or p["last_seen"] < now - self.ttl_s:
                dead_nodes.add(node_id)

        # неизвестные узлы (нет записи в peers — например, ещё не успели
        # анонситься) получают отсрочку по возрасту самого клейма: свежий
        # клейм от только что появившегося узла не должен протухать раньше
        # ttl только из-за того, что discovery ещё не долетел
        for job_id, c in all_claims:
            node_id = c["node_id"]
            if node_id == self.node_id:
                continue
            if not self.peer_allowed(node_id):
                dead_nodes.add(node_id)
                continue
            if node_id in peers:
                continue
            if c["claimed_at"] < now - self.ttl_s:
                dead_nodes.add(node_id)

        released = [(job_id, c["frame"]) for job_id, c in all_claims
                   if c["node_id"] in dead_nodes]
        for node_id in dead_nodes:
            self.db.drop_claims_of(node_id)

        if self._active_job_id is not None and self._placeholder_remover is not None:
            current = (self._current_frame_provider()
                      if self._current_frame_provider else None)
            for job_id, frame in released:
                if job_id != self._active_job_id:
                    continue
                if current is None or frame > current:
                    row = self.db.get_frame(job_id, frame)
                    if row is None or row["status"] != "DONE":
                        self._placeholder_remover(frame)

        return released

    def claimed_frames(self, job_id) -> set[int]:
        # Зеркалит живость sweep() ПО УЗЛУ (в пределах этой задачи): известный
        # узел (есть в peers) жив по свежему last_seen; неизвестный (анонс ещё
        # не долетел) жив, только пока ВСЕ его клеймы ЭТОЙ задачи свежее ttl —
        # один протухший клейм делает узел мёртвым, и sweep дропнет все его
        # клеймы разом (drop_claims_of), поэтому и здесь ни один его кадр этой
        # задачи не считается занятым. (sweep оценивает ghost-узел по клеймам
        # ВСЕХ задач; здесь — только по этой. Расхождение возможно, лишь если
        # ghost держит протухший клейм на ДРУГОЙ задаче: тогда мы ещё считаем
        # его свежий кадр занятым до ближайшего свипа — консервативно и
        # безопасно: планировщик просто чуть подождёт, дубля рендера не будет.)
        now = time.time()
        peers = {p["node_id"]: p for p in self.db.peers()}
        claims = [c for c in self.db.claims(job_id) if c["node_id"] != self.node_id]
        dead: set[str] = set()
        for c in claims:
            node_id = c["node_id"]
            p = peers.get(node_id)
            if not self.peer_allowed(node_id):
                dead.add(node_id)
            elif p is not None:
                if not self.peer_allowed(node_id) or p["last_seen"] < now - self.ttl_s:
                    dead.add(node_id)  # известный, но протухший узел
            elif c["claimed_at"] < now - self.ttl_s:
                dead.add(node_id)  # неизвестный узел с протухшим клеймом
        return {c["frame"] for c in claims if c["node_id"] not in dead}
