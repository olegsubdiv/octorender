import asyncio
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from rman.db import Database
from rman.models import FrameStatus, JobStatus
from rman.net import delivery
from rman.net.claims import ClaimsRuntime
from rman.net.delivery import DeliveryQueue, frame_filename
from rman.net.service import NetworkService
from rman.net.transport import InMemoryHub
from rman.net.worker import blender_mm, prepare_remote_job
from rman.queue_manager import QueueManager, output_dir_for


def _job(**kw):
    job = {
        "id": "job1",
        "owner_id": "owner-node",
        "blender_id": "cached-5.2",
        "manifest_json": json.dumps([
            {"relpath": "scene.blend", "sha256": "h0", "size": 10},
            {"relpath": "tex/wood.png", "sha256": "h1", "size": 20},
        ]),
    }
    job.update(kw)
    return job


class TestBlenderMm:
    def test_cached_id(self):
        assert blender_mm("cached-5.2") == "5.2"

    def test_installed_full_version(self):
        assert blender_mm("5.2.1") == "5.2"

    def test_none(self):
        assert blender_mm(None) is None

    def test_single_component_is_insufficient(self):
        assert blender_mm("5") is None


def test_prepare_happy_path(tmp_path):
    phases = []
    calls = {}

    def ensure_blender(mm, blenders_dir, cache, peers):
        calls["blender_mm"] = mm
        return tmp_path / "blender" / "blender.exe"

    def ensure_files(cache, manifest, peers, owner_id=None):
        calls["files_owner"] = owner_id
        calls["files_manifest"] = manifest
        return True, None

    def materialize(cache, manifest, work_dir):
        calls["work_dir"] = work_dir

    result = prepare_remote_job(
        _job(), cache=object(), peers=[], blenders_dir=tmp_path / "bl",
        work_root=tmp_path / "work", progress=phases.append,
        ensure_blender=ensure_blender, ensure_files=ensure_files,
        materialize=materialize)

    exe, work_dir = result
    assert exe == tmp_path / "blender" / "blender.exe"
    assert work_dir == tmp_path / "work" / "job1"
    assert calls["blender_mm"] == "5.2"           # выведено из cached-5.2
    assert calls["files_owner"] == "owner-node"    # владелец первым
    assert calls["work_dir"] == tmp_path / "work" / "job1"
    # фазы прогресса в правильном порядке, с русскими текстами
    assert len(phases) == 3
    assert "Blender" in phases[0]
    assert "файл" in phases[1].lower()
    assert "рабоч" in phases[2].lower()


def test_prepare_fails_when_blender_unavailable(tmp_path):
    result = prepare_remote_job(
        _job(), cache=object(), peers=[], blenders_dir=tmp_path, work_root=tmp_path,
        ensure_blender=lambda *a, **k: None,
        ensure_files=lambda *a, **k: (True, None),
        materialize=lambda *a, **k: None)
    exe, reason = result
    assert exe is None
    assert "Blender" in reason


def test_prepare_fails_when_files_missing(tmp_path):
    materialized = {"called": False}

    def materialize(*a, **k):
        materialized["called"] = True

    result = prepare_remote_job(
        _job(), cache=object(), peers=[], blenders_dir=tmp_path, work_root=tmp_path,
        ensure_blender=lambda *a, **k: tmp_path / "b.exe",
        ensure_files=lambda *a, **k: (False, "Файл tex/wood.png не найден ни у одного узла"),
        materialize=materialize)
    exe, reason = result
    assert exe is None
    assert "не найден" in reason
    assert materialized["called"] is False  # до materialize не дошли


def test_prepare_fails_without_manifest(tmp_path):
    result = prepare_remote_job(
        _job(manifest_json=None), cache=object(), peers=[], blenders_dir=tmp_path,
        work_root=tmp_path,
        ensure_blender=lambda *a, **k: tmp_path / "b.exe",
        ensure_files=lambda *a, **k: (True, None),
        materialize=lambda *a, **k: None)
    exe, reason = result
    assert exe is None
    assert "манифест" in reason.lower()


def test_prepare_fails_when_blender_version_unknown(tmp_path):
    result = prepare_remote_job(
        _job(blender_id=None), cache=object(), peers=[], blenders_dir=tmp_path,
        work_root=tmp_path,
        ensure_blender=lambda *a, **k: tmp_path / "b.exe",
        ensure_files=lambda *a, **k: (True, None),
        materialize=lambda *a, **k: None)
    exe, reason = result
    assert exe is None
    assert "верси" in reason.lower()


# --- сквозной распределённый рендер на виртуальных узлах ---

class FarmRunner:
    """Симулирует Blender с skip-existing: для кадра [s..e] если на месте вывода
    уже есть файл (0-байтовый плейсхолдер ИЛИ готовый кадр) — событие 'skipped';
    иначе пишет реальный файл и 'saved'. Задержка на кадр — для гонок клеймов."""
    instances: list = []
    frame_delay = 0.0

    def __init__(self, argv, log_path):
        self.argv = argv
        self.log_path = Path(log_path)
        self.killed = False
        FarmRunner.instances.append(self)

    def _out(self, frame: int) -> Path:
        tpl = self.argv[self.argv.index("-o") + 1]
        out_dir = output_dir_for(self.argv[2], tpl)
        return out_dir / frame_filename(tpl, frame, "PNG")

    async def run(self, on_event) -> int:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("log", encoding="utf-8")
        s = int(self.argv[self.argv.index("-s") + 1])
        e = int(self.argv[self.argv.index("-e") + 1])
        for frame in range(s, e + 1):
            if self.killed:
                return -9
            out = self._out(frame)
            if out.exists() and out.stat().st_size == 0:
                on_event({"type": "skipped", "frame": frame, "path": str(out)})
                continue
            on_event({"type": "frame", "frame": frame})
            if self.frame_delay:
                await asyncio.sleep(self.frame_delay)
            if self.killed:
                return -9
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(f"F{frame}".encode())
            on_event({"type": "saved", "frame": frame, "path": str(out)})
            await asyncio.sleep(0)
        return 0

    def kill(self):
        self.killed = True


class _FakeResp:
    def __init__(self, body):
        self.status_code = 200
        self._body = body

    def json(self):
        return self._body


class DeliveryShim:
    """POST воркера на /api/net/frame/... маршрутизируем прямо в owner_receive_frame
    узла-владельца (доставка файлов идёт по HTTP, не через bus-репликацию)."""
    def __init__(self, owner_qm):
        self.owner_qm = owner_qm
        self.fail = False

    def post(self, url, content=None, timeout=None):
        if self.fail:
            raise OSError("owner offline")
        u = urlparse(url)
        parts = u.path.strip("/").split("/")  # api/net/frame/{job}/{frame}
        job_id, frame = parts[-2], int(parts[-1])
        q = parse_qs(u.query)
        body = delivery.owner_receive_frame(self.owner_qm, job_id, frame,
                                            q["sha256"][0], q["node_id"][0], content)
        return _FakeResp(body)


def _node(tmp_path, hub, nid, **qm_kw):
    db = Database(tmp_path / f"{nid}.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path / nid, resolve_blender=lambda b: "bl.exe",
                      node_id=nid, runner_factory=FarmRunner,
                      blender_available=lambda v: True, peers_provider=db.peers, **qm_kw)
    claims = ClaimsRuntime(db, nid, qm.bus)
    qm.claims = claims
    svc = NetworkService(db, qm, nid, claims=claims)
    svc.transport = hub.register(nid, svc.handle_remote_event, svc.local_snapshot)
    svc.attach()
    return db, qm


def _make_farm(tmp_path, hub, monkeypatch):
    FarmRunner.instances = []
    FarmRunner.frame_delay = 0.0
    db_a, qm_a = _node(tmp_path, hub, "A")                       # владелец
    db_b, qm_b = _node(tmp_path, hub, "B", online=lambda: True)  # воркер
    shim = DeliveryShim(qm_a)
    qm_b.delivery = DeliveryQueue(db_b, tmp_path / "B", "B", http=shim)
    now = time.time()
    db_b.upsert_peer("A", "A", "127.0.0.1", 8720, now, "{}")  # B знает владельца A
    db_a.upsert_peer("B", "B", "127.0.0.1", 8720, now, "{}")  # A знает воркера B (живость)
    # подготовка на B замокана: рабочая папка + фейковый exe (FarmRunner blend не читает)
    monkeypatch.setattr("rman.queue_manager.prepare_remote_job",
                        lambda job, **k: ("bl.exe", tmp_path / "B" / "work" / job["id"]))
    return (db_a, qm_a), (db_b, qm_b), shim


def _seed_job(db_a, qm_a, aout, frames=(1, 4)):
    job = db_a.create_job("bl.blend", "S", frames[0], frames[1],
                          output_override=str(aout) + "/")
    db_a.update_job(job["id"], _from_network=True, owner_id="A",
                    manifest_json=json.dumps([{"relpath": "s.blend", "sha256": "h", "size": 1}]))
    qm_a._emit_job(job["id"])  # реплицировать задачу на B (кадры B заведёт сам)
    return job


async def _run_until(qm, db, cond, task=None, timeout=6.0):
    own = task or asyncio.create_task(qm.run_loop())
    for _ in range(int(timeout / 0.02)):
        await asyncio.sleep(0.02)
        if cond():
            break
    return own


async def test_worker_renders_only_unclaimed_and_delivers(tmp_path, monkeypatch):
    # B рендерит только НЕзастолблённые владельцем кадры (плейсхолдеры на клеймы A),
    # и доставляет их файлы владельцу A
    hub = InMemoryHub()
    (db_a, qm_a), (db_b, qm_b), shim = _make_farm(tmp_path, hub, monkeypatch)
    aout = tmp_path / "aout"
    job = _seed_job(db_a, qm_a, aout, frames=(1, 4))
    qm_a.claims.local_claim(job["id"], 3)   # A застолбил 3-4 (рендерит сам)
    qm_a.claims.local_claim(job["id"], 4)

    qm_b.set_render_on(True)
    tb = await _run_until(qm_b, db_b, lambda: all(
        f["status"] == FrameStatus.DONE.value
        for f in db_b.frames(job["id"]) if f["frame"] in (1, 2))
        and len([f for f in db_b.frames(job["id"])]) >= 4)
    qm_b.delivery.pump()
    qm_b.stop()
    await asyncio.wait_for(tb, timeout=5)

    fb = {f["frame"]: f for f in db_b.frames(job["id"])}
    assert fb[1]["status"] == FrameStatus.DONE.value
    assert fb[2]["status"] == FrameStatus.DONE.value
    assert fb[3]["status"] != FrameStatus.DONE.value   # клеймы A — B их не рендерил
    assert fb[4]["status"] != FrameStatus.DONE.value
    # файлы 1-2 доставлены владельцу A
    fa = {f["frame"]: f for f in db_a.frames(job["id"])}
    assert fa[1]["status"] == FrameStatus.DONE.value
    assert (aout / "0001.png").read_bytes() == b"F1"
    assert (aout / "0002.png").read_bytes() == b"F2"


async def test_end_to_end_owner_closes_when_all_frames_delivered(tmp_path, monkeypatch):
    # A и B делят задачу: B рендерит+доставляет свою часть, A — свою; когда все
    # кадры DONE с файлами, задачу закрывает ВЛАДЕЛЕЦ A
    hub = InMemoryHub()
    (db_a, qm_a), (db_b, qm_b), shim = _make_farm(tmp_path, hub, monkeypatch)
    aout = tmp_path / "aout"
    job = _seed_job(db_a, qm_a, aout, frames=(1, 4))
    qm_a.claims.local_claim(job["id"], 3)   # A возьмёт 3-4
    qm_a.claims.local_claim(job["id"], 4)

    # B рендерит дыры 1-2 и доставляет
    qm_b.set_render_on(True)
    tb = await _run_until(qm_b, db_b, lambda: all(
        {f["frame"]: f for f in db_b.frames(job["id"])}.get(n, {}).get("status")
        == FrameStatus.DONE.value for n in (1, 2)))
    qm_b.delivery.pump()
    qm_b.stop()
    await asyncio.wait_for(tb, timeout=5)

    # A рендерит свои 3-4 и закрывает задачу
    qm_a.set_render_on(True)
    ta = await _run_until(qm_a, db_a,
                          lambda: db_a.get_job(job["id"])["status"] == JobStatus.DONE.value)
    qm_a.stop()
    await asyncio.wait_for(ta, timeout=5)

    assert db_a.get_job(job["id"])["status"] == JobStatus.DONE.value
    fa = {f["frame"]: f for f in db_a.frames(job["id"])}
    for n in (1, 2, 3, 4):
        assert fa[n]["status"] == FrameStatus.DONE.value
        assert Path(fa[n]["output_file"]).exists()


async def test_owner_offline_then_returns_delivers_pending(tmp_path, monkeypatch):
    # доставка падает (владелец офлайн) → кадры копятся в очереди, файлы на диске
    # воркера; владелец «вернулся» → pump доставляет всё
    hub = InMemoryHub()
    (db_a, qm_a), (db_b, qm_b), shim = _make_farm(tmp_path, hub, monkeypatch)
    aout = tmp_path / "aout"
    job = _seed_job(db_a, qm_a, aout, frames=(1, 2))

    shim.fail = True  # владелец офлайн
    qm_b.set_render_on(True)
    tb = await _run_until(qm_b, db_b, lambda: all(
        {f["frame"]: f for f in db_b.frames(job["id"])}.get(n, {}).get("status")
        == FrameStatus.DONE.value for n in (1, 2)))
    qm_b.delivery.pump()  # доставка падает — записи остаются
    assert qm_b.delivery.pending_count(job["id"]) == 2
    qm_b.stop()
    await asyncio.wait_for(tb, timeout=5)

    shim.fail = False  # владелец вернулся
    assert qm_b.delivery.pump() == 2
    assert qm_b.delivery.pending_count(job["id"]) == 0
    fa = {f["frame"]: f for f in db_a.frames(job["id"])}
    assert fa[1]["status"] == FrameStatus.DONE.value and fa[2]["status"] == FrameStatus.DONE.value


async def test_worker_death_frees_frames_owner_refills(tmp_path, monkeypatch):
    # B взял задачу и «исчез», отрендерив не всё; его клеймы протухают (peer
    # last_seen устарел) → владелец A добирает оставшиеся кадры и закрывает задачу
    hub = InMemoryHub()
    (db_a, qm_a), (db_b, qm_b), shim = _make_farm(tmp_path, hub, monkeypatch)
    aout = tmp_path / "aout"
    job = _seed_job(db_a, qm_a, aout, frames=(1, 4))
    qm_a.claims.ttl_s = 0.3   # быстрое протухание для теста

    # B клеймит и рендерит 1-2, доставляет; клеймит 3-4 (не успевает — «умирает»)
    db_b.update_job(job["id"], _from_network=True, status=JobStatus.RENDERING.value)
    for fr in (1, 2, 3, 4):
        db_b.update_frame(job["id"], fr, status=FrameStatus.PENDING.value)
    qm_b.claims.local_claim(job["id"], 1)
    qm_b.claims.local_claim(job["id"], 2)
    qm_b.claims.local_claim(job["id"], 3)
    qm_b.claims.local_claim(job["id"], 4)
    # доставляем 1-2 владельцу вручную (как будто B успел)
    for fr in (1, 2):
        data = f"F{fr}".encode()
        import hashlib
        delivery.owner_receive_frame(qm_a, job["id"], fr,
                                     hashlib.sha256(data).hexdigest(), "B", data)
    # B «умер»: его peer у A протухает
    db_a.upsert_peer("B", "B", "127.0.0.1", 8720, time.time() - 10, "{}")
    time.sleep(0.4)  # клеймы B старше ttl

    # A запускает очередь: клеймы B мертвы → 3-4 свободны → A их добирает
    qm_a.set_render_on(True)
    ta = await _run_until(qm_a, db_a,
                          lambda: db_a.get_job(job["id"])["status"] == JobStatus.DONE.value,
                          timeout=8.0)
    qm_a.stop()
    await asyncio.wait_for(ta, timeout=5)

    assert db_a.get_job(job["id"])["status"] == JobStatus.DONE.value
    fa = {f["frame"]: f for f in db_a.frames(job["id"])}
    for n in (1, 2, 3, 4):
        assert fa[n]["status"] == FrameStatus.DONE.value


async def test_stale_zero_byte_placeholder_is_rendered_not_marked_done(tmp_path, monkeypatch):
    # устаревший 0-байтовый плейсхолдер (от брошенного клейма) НЕ должен быть
    # засчитан DONE — кадр перерендеривается в реальный файл (иначе тихая потеря)
    hub = InMemoryHub()
    (db_a, qm_a), (db_b, qm_b), shim = _make_farm(tmp_path, hub, monkeypatch)
    aout = tmp_path / "aout"
    aout.mkdir()
    job = db_a.create_job("bl.blend", "S", 1, 3, output_override=str(aout) + "/")
    db_a.update_job(job["id"], _from_network=True, owner_id="A")
    (aout / "0002.png").write_bytes(b"")  # мусорный 0-байтовый плейсхолдер кадра 2

    qm_a.set_render_on(True)
    ta = await _run_until(qm_a, db_a,
                          lambda: db_a.get_job(job["id"])["status"] == JobStatus.DONE.value)
    qm_a.stop()
    await asyncio.wait_for(ta, timeout=5)

    fa = {f["frame"]: f for f in db_a.frames(job["id"])}
    assert fa[2]["status"] == FrameStatus.DONE.value
    assert (aout / "0002.png").read_bytes() == b"F2"  # реальный кадр, не пустой


def test_prepare_aborts_on_deadline(tmp_path):
    # без верхней границы зависшая подготовка держала run_loop, и узел
    # переставал рендерить в том числе СВОИ задачи
    from rman.net import worker
    job = {"id": "j1", "manifest_json": '[{"relpath": "s.blend", "sha256": "a"}]',
           "blender_id": "5.2.1", "owner_id": "other"}
    calls = []
    exe, reason = worker.prepare_remote_job(
        job, cache=None, peers=[], blenders_dir=tmp_path, work_root=tmp_path,
        deadline=time.monotonic() - 1,          # дедлайн уже истёк
        ensure_blender=lambda *a, **kw: calls.append("blender") or tmp_path)
    assert exe is None
    assert "не уложилась" in reason
    assert calls == [], "фазы не должны стартовать после истечения дедлайна"


def test_prepare_aborts_when_render_switched_off(tmp_path):
    from rman.net import worker
    job = {"id": "j1", "manifest_json": '[{"relpath": "s.blend", "sha256": "a"}]',
           "blender_id": "5.2.1", "owner_id": "other"}
    exe, reason = worker.prepare_remote_job(
        job, cache=None, peers=[], blenders_dir=tmp_path, work_root=tmp_path,
        should_abort=lambda: True,
        ensure_blender=lambda *a, **kw: tmp_path)
    assert exe is None
    assert "Рендер выключен" in reason


def test_prepare_checks_abort_between_phases(tmp_path):
    """Отмена между фазами: Blender уже получен, дальше идти не должны."""
    from rman.net import worker
    job = {"id": "j1", "manifest_json": '[{"relpath": "s.blend", "sha256": "a"}]',
           "blender_id": "5.2.1", "owner_id": "other"}
    phases = []
    aborted = {"on": False}

    def ensure_blender(*a, **kw):
        phases.append("blender")
        aborted["on"] = True      # рендер выключили во время скачивания Blender
        return tmp_path

    exe, reason = worker.prepare_remote_job(
        job, cache=None, peers=[], blenders_dir=tmp_path, work_root=tmp_path,
        should_abort=lambda: aborted["on"],
        ensure_blender=ensure_blender,
        ensure_files=lambda *a, **kw: phases.append("files") or (True, None))
    assert exe is None
    assert phases == ["blender"], "скачивание файлов не должно начаться"
