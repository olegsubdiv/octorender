import asyncio
import hashlib
import io
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rman.db import Database
from rman.models import JobStatus
from rman.net.files import CHUNK_SIZE, FileCache
from rman.net.service import NetworkService
from rman.queue_manager import QueueManager
from rman import api, config


class InstantRunner:
    def __init__(self, argv, log_path):
        self.argv = argv
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("test log line", encoding="utf-8")

    async def run(self, on_event) -> int:
        out_dir = self.log_path.parent.parent / "out"   # <data_dir>/out
        out_dir.mkdir(parents=True, exist_ok=True)
        s = int(self.argv[self.argv.index("-s") + 1])
        e = int(self.argv[self.argv.index("-e") + 1])
        for frame in range(s, e + 1):
            on_event({"type": "frame", "frame": frame})
            path = out_dir / f"f_{frame:04d}.png"
            path.write_bytes(b"x")
            on_event({"type": "saved", "path": str(path)})
            await asyncio.sleep(0)
        return 0

    def kill(self):
        pass


BLENDERS = [{"id": "4.4.3", "version": "4.4.3", "path": "C:/fake/blender.exe"}]

PROBE_DATA = {
    "file_version": "4.4.3",
    "active_scene": "Scene",
    "scenes": [
        {"name": "Scene", "frame_start": 1, "frame_end": 3, "camera": "Cam",
         "engine": "CYCLES", "output_path": "C:/out/", "file_format": "PNG"},
    ],
}


@pytest.fixture
def qm(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    db = Database(tmp_path / "t.sqlite3")
    return QueueManager(db, data_dir=tmp_path,
                        resolve_blender=lambda bid: "C:/fake/blender.exe",
                        runner_factory=InstantRunner,
                        probe=lambda p: PROBE_DATA,
                        suggest_blender=lambda v: "4.4.3")


@pytest.fixture
def client(qm, tmp_path):
    app = api.create_app(qm, get_blenders=lambda: BLENDERS,
                         rescan_blenders=lambda: BLENDERS)
    net = NetworkService(qm.db, qm, "test-node")
    net.attach()
    app.state.net = net
    app.state.cache = FileCache(qm.db, tmp_path / "cache", limit_bytes=10 ** 9)
    app.state.blenders_dir = tmp_path / "blenders"
    with TestClient(app) as c:
        yield c


def _blend(tmp_path, name="s.blend") -> str:
    p = tmp_path / name
    p.touch()
    return str(p)


def _wait_job_status(client, job_id, statuses, timeout=5.0):
    deadline = time.monotonic() + timeout
    job = None
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job.get("status") in statuses:
            return job
        time.sleep(0.02)
    raise AssertionError(f"status not reached: {statuses}, now {job}")


def test_state_empty(client):
    r = client.get("/api/state")
    assert r.status_code == 200
    body = r.json()
    assert body["jobs"] == []
    assert body["render_on"] is False
    assert body["blenders"] == BLENDERS
    assert "name" in body["node"]


def test_add_job_and_render_to_done(client, tmp_path):
    blend = _blend(tmp_path)
    r = client.post("/api/jobs", json={"blend_paths": [blend]})
    assert r.status_code == 201
    job_id = r.json()[0]["id"]
    job = _wait_job_status(client, job_id, {JobStatus.QUEUED.value})
    assert job["scene"] == "Scene"           # значения из фонового анализа
    assert (job["frame_start"], job["frame_end"]) == (1, 3)
    assert job["enabled"] == 0  # approval gate: новый файл не апрувлен
    client.post(f"/api/jobs/{job_id}/enabled", json={"enabled": True})
    client.post("/api/render", json={"on": True})
    job = _wait_job_status(client, job_id, {JobStatus.DONE.value})
    assert job["frames_done"] == 3
    assert len(job["frames"]) == 3
    log = client.get(f"/api/jobs/{job_id}/log")
    assert "test log" in log.text


def test_frame_thumb(client, qm, tmp_path):
    from PIL import Image
    blend = _blend(tmp_path)
    job_id = client.post("/api/jobs", json={"blend_paths": [blend]}).json()[0]["id"]
    _wait_job_status(client, job_id, {JobStatus.QUEUED.value})  # кадры 1..3 созданы
    png = tmp_path / "frame2.png"
    Image.new("RGB", (640, 360), (30, 90, 180)).save(png, "PNG")
    qm.db.update_frame(job_id, 2, status="DONE", output_file=str(png), finished_at=123.0)

    r = client.get(f"/api/jobs/{job_id}/frame/2/thumb")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    # B35: лимит поднят до 512 (панель окна ~380px); >256 доказывает, что
    # старый лимит не действует, суффикс размера в имени кэша отсекает
    # устаревшие 256px-файлы
    w = Image.open(io.BytesIO(r.content)).size[0]
    assert 256 < w <= 512
    assert list((tmp_path / "previews").glob("*_thumb512_*.png")) != []
    # запись кэша атомарная (tmp + replace) — огрызков не остаётся
    assert list((tmp_path / "previews").glob("*.tmp")) == []

    assert client.get(f"/api/jobs/{job_id}/frame/1/thumb").status_code == 404  # не готов
    assert client.get(f"/api/jobs/{job_id}/frame/99/thumb").status_code == 404  # нет кадра
    assert client.get("/api/jobs/nope/frame/2/thumb").status_code == 404       # нет задачи


def test_job_actions_and_sort_order(client, tmp_path):
    blend1 = _blend(tmp_path, "a.blend")
    blend2 = _blend(tmp_path, "b.blend")
    job_id = client.post("/api/jobs", json={"blend_paths": [blend1]}).json()[0]["id"]
    _wait_job_status(client, job_id, {JobStatus.QUEUED.value})
    r = client.post(f"/api/jobs/{job_id}/action", json={"action": "cancel"})
    assert r.json()["status"] == JobStatus.CANCELED.value
    other_id = client.post("/api/jobs", json={"blend_paths": [blend2]}).json()[0]["id"]
    _wait_job_status(client, other_id, {JobStatus.QUEUED.value})
    r = client.patch(f"/api/jobs/{job_id}", json={"sort_order": -1})
    assert r.json()["sort_order"] == -1
    # job_id перемещён в начало очереди перед other_id
    ids = [j["id"] for j in client.get("/api/state").json()["jobs"]]
    assert ids.index(job_id) < ids.index(other_id)
    assert client.delete(f"/api/jobs/{job_id}").status_code == 204
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


def test_add_job_rejects_video_format(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    db = Database(tmp_path / "v.sqlite3")
    video_data = {**PROBE_DATA,
                  "scenes": [{**PROBE_DATA["scenes"][0], "file_format": "FFMPEG"}]}
    qm = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "blender",
                      probe=lambda p: video_data, suggest_blender=lambda v: "4.4.3")
    app = api.create_app(qm, get_blenders=lambda: BLENDERS,
                         rescan_blenders=lambda: BLENDERS)
    with TestClient(app) as c:
        blend = _blend(tmp_path)
        job_id = c.post("/api/jobs", json={"blend_paths": [blend]}).json()[0]["id"]
        job = _wait_job_status(c, job_id, {JobStatus.ERROR.value})
        assert "Видео-формат" in job["error"]


def test_add_jobs_empty_list_400(client):
    r = client.post("/api/jobs", json={"blend_paths": []})
    assert r.status_code == 400


def test_add_jobs_rejects_non_blend_file(client, tmp_path):
    other = tmp_path / "s.txt"
    other.touch()
    r = client.post("/api/jobs", json={"blend_paths": [str(other)]})
    assert r.status_code == 400


def test_add_jobs_missing_file_404(client):
    r = client.post("/api/jobs", json={"blend_paths": ["C:/no/such.blend"]})
    assert r.status_code == 404


def test_unknown_job_action_400(client, tmp_path):
    blend = _blend(tmp_path)
    job_id = client.post("/api/jobs", json={"blend_paths": [blend]}).json()[0]["id"]
    r = client.post(f"/api/jobs/{job_id}/action", json={"action": "pause"})
    assert r.status_code == 400


def test_cancel_done_job_409(client, tmp_path):
    blend = _blend(tmp_path)
    job_id = client.post("/api/jobs", json={"blend_paths": [blend]}).json()[0]["id"]
    _wait_job_status(client, job_id, {JobStatus.QUEUED.value})
    client.post(f"/api/jobs/{job_id}/enabled", json={"enabled": True})
    client.post("/api/render", json={"on": True})
    job = _wait_job_status(client, job_id, {JobStatus.DONE.value})
    assert job["status"] == JobStatus.DONE.value
    r = client.post(f"/api/jobs/{job_id}/action", json={"action": "cancel"})
    assert r.status_code == 409


def test_retry_error_job_endpoint(client, qm, tmp_path):
    blend = _blend(tmp_path)
    job_id = client.post("/api/jobs", json={"blend_paths": [blend]}).json()[0]["id"]
    _wait_job_status(client, job_id, {JobStatus.QUEUED.value})
    qm.db.update_job(job_id, status=JobStatus.ERROR.value, error="boom")
    r = client.post(f"/api/jobs/{job_id}/action", json={"action": "retry"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == JobStatus.QUEUED.value
    assert body["error"] is None


def test_retry_queued_job_409(client, tmp_path):
    blend = _blend(tmp_path)
    job_id = client.post("/api/jobs", json={"blend_paths": [blend]}).json()[0]["id"]
    _wait_job_status(client, job_id, {JobStatus.QUEUED.value})
    r = client.post(f"/api/jobs/{job_id}/action", json={"action": "retry"})
    assert r.status_code == 409


def test_set_job_enabled_endpoint(client, tmp_path):
    blend = _blend(tmp_path)
    job = client.post("/api/jobs", json={"blend_paths": [blend]}).json()[0]
    r = client.post(f"/api/jobs/{job['id']}/enabled", json={"enabled": False})
    assert r.status_code == 200
    assert r.json()["enabled"] == 0


def test_render_endpoint(client):
    r = client.post("/api/render", json={"on": True})
    assert r.status_code == 200 and r.json()["on"] is True


def test_settings_roundtrip(client):
    r = client.put("/api/settings", json={"language": "en"})
    assert r.status_code == 200
    assert client.get("/api/settings").json()["language"] == "en"


def test_render_devices_are_local_settings(client, monkeypatch):
    option = {"name": "GPU model", "backend": "OPTIX", "value": "GPU:OPTIX:gpu-id"}
    monkeypatch.setattr("rman.render_device.detect_devices", lambda exe: [option])
    assert client.get("/api/blenders/render-devices").json() == [option]
    assert client.get("/api/settings").json()["render_device"] == "AUTO"
    valid = client.put("/api/settings", json={"render_device": option["value"]})
    assert valid.status_code == 200
    invalid = client.put("/api/settings", json={"render_device": "GPU:UNKNOWN:card"})
    assert invalid.status_code == 400
    assert client.get("/api/settings").json()["render_device"] == option["value"]


def test_ws_receives_state_and_job_update(client, tmp_path):
    blend = _blend(tmp_path)
    with client.websocket_connect("/ws") as ws:
        first = ws.receive_json()
        assert first["type"] == "state"
        client.post("/api/jobs", json={"blend_paths": [blend]})
        evt = ws.receive_json()
        assert evt["type"] == "job_update"
        assert evt["job"]["status"] == JobStatus.ANALYZING.value
        evt2 = ws.receive_json()
        assert evt2["type"] == "job_update"
        assert evt2["job"]["status"] == JobStatus.QUEUED.value


def test_node_info_shape():
    from rman import sysinfo
    info = sysinfo.node_info()
    assert info["cores"] >= 1
    assert info["ram_gb"] > 0
    assert set(info) == {"name", "gpu", "cores", "ram_gb", "cpu_percent", "app_version"}


def test_ws_two_clients_both_receive(client, tmp_path):
    blend = _blend(tmp_path)
    with client.websocket_connect("/ws") as ws1, client.websocket_connect("/ws") as ws2:
        assert ws1.receive_json()["type"] == "state"
        assert ws2.receive_json()["type"] == "state"
        client.post("/api/jobs", json={"blend_paths": [blend]})
        assert ws1.receive_json()["type"] == "job_update"
        assert ws2.receive_json()["type"] == "job_update"


def test_blenders_and_node_endpoints(client):
    assert client.get("/api/blenders").json() == BLENDERS
    assert client.post("/api/blenders/scan").json() == BLENDERS
    node = client.get("/api/node").json()
    assert set(node) == {"name", "gpu", "cores", "ram_gb", "cpu_percent", "app_version"}


def test_mount_frontend_serves_index(client, tmp_path):
    # create_app уже поднят фикстурой; статику проверяем отдельным приложением
    from fastapi.testclient import TestClient as TC
    from rman.db import Database as DB2
    from rman.queue_manager import QueueManager as QM2
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><body>RMAN</body></html>", encoding="utf-8")
    db2 = DB2(tmp_path / "t2.sqlite3")
    qm2 = QM2(db2, data_dir=tmp_path, resolve_blender=lambda b: "x",
              runner_factory=InstantRunner)
    app2 = api.create_app(qm2, get_blenders=lambda: [], rescan_blenders=lambda: [])
    api.mount_frontend(app2, dist)
    with TC(app2) as c2:
        r = c2.get("/")
        assert r.status_code == 200
        assert "RMAN" in r.text
        assert c2.get("/api/state").status_code == 200  # API не перекрыт статикой


def test_patch_edit_scene_resets_frames_and_requeues(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], status="DONE",
                     scenes_json='[{"name":"Shot","frame_start":5,"frame_end":6,'
                                 '"camera":null,"engine":"CYCLES",'
                                 '"output_path":"//o/","file_format":"PNG"}]')
    r = client.patch(f"/api/jobs/{job['id']}",
                     json={"scene": "Shot", "frame_start": 5, "frame_end": 6})
    assert r.status_code == 200
    assert r.json()["status"] == "QUEUED"
    assert [f["frame"] for f in qm.db.frames(job["id"])] == [5, 6]


def _job_with_scenes(qm, tmp_path, *scenes):
    job = qm.db.create_job(blend_path=_blend(tmp_path), scene="Scene",
                           frame_start=1, frame_end=2, blender_id=None,
                           output_override=None)
    qm.db.update_job(job["id"], scenes_json=json.dumps(list(scenes)))
    return job


def test_patch_scene_unknown_rejected(client, qm, tmp_path):
    job = _job_with_scenes(qm, tmp_path,
        {"name": "Scene", "file_format": "PNG", "output_path": "//o/"})
    r = client.patch(f"/api/jobs/{job['id']}", json={"scene": "Nope"})
    assert r.status_code == 400
    assert "Сцена не найдена" in r.json()["detail"]


def test_patch_scene_video_format_rejected(client, qm, tmp_path):
    job = _job_with_scenes(qm, tmp_path,
        {"name": "Scene", "file_format": "PNG", "output_path": "//o/"},
        {"name": "Video", "file_format": "FFMPEG", "output_path": "//o/"})
    r = client.patch(f"/api/jobs/{job['id']}", json={"scene": "Video"})
    assert r.status_code == 400
    assert "Видео-формат" in r.json()["detail"]
    # задача не изменилась
    assert qm.db.get_job(job["id"])["scene"] == "Scene"


def test_patch_fields_blocked_while_rendering(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], status="RENDERING")
    r = client.patch(f"/api/jobs/{job['id']}", json={"frame_end": 5})
    assert r.status_code == 409
    # sort_order можно всегда
    r2 = client.patch(f"/api/jobs/{job['id']}", json={"sort_order": 99.5})
    assert r2.status_code == 200
    assert r2.json()["sort_order"] == 99.5


def test_patch_blender_only_keeps_progress(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_frame(job["id"], 1, status="DONE")
    qm.db.update_job(job["id"], status="ERROR")
    r = client.patch(f"/api/jobs/{job['id']}", json={"blender_id": "b44"})
    assert r.status_code == 200
    assert r.json()["status"] == "ERROR"
    assert r.json()["frames_done"] == 1


def test_patch_bad_range(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    r = client.patch(f"/api/jobs/{job['id']}",
                     json={"frame_start": 9, "frame_end": 5})
    assert r.status_code == 400


def test_patch_explicit_null_rejected(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    for body in ({"scene": None}, {"frame_start": None}, {"frame_end": None}):
        r = client.patch(f"/api/jobs/{job['id']}", json=body)
        assert r.status_code == 400, body


def test_patch_foreign_job_forbidden(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], owner_id="other-node")
    r = client.patch(f"/api/jobs/{job['id']}", json={"frame_end": 99})
    assert r.status_code == 403
    assert "владелец" in r.json()["detail"]


def test_patch_foreign_job_allows_sort_order(client, qm):
    # порядок в СВОЕЙ очереди — локальное дело, чужую задачу двигать можно
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], owner_id="other-node")
    r = client.patch(f"/api/jobs/{job['id']}", json={"sort_order": 3.0})
    assert r.status_code == 200


def _make_foreign_done(qm) -> str:
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], owner_id="other-node",
                     status=JobStatus.DONE.value)
    return job["id"]


def test_hide_foreign_done_204_and_absent_from_state(client, qm):
    job_id = _make_foreign_done(qm)
    r = client.post(f"/api/jobs/{job_id}/hide")
    assert r.status_code == 204
    assert qm.db.get_job(job_id)["hidden_at"] is not None       # данные живы
    ids = [j["id"] for j in client.get("/api/state").json()["jobs"]]
    assert job_id not in ids


def test_hide_own_job_400(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], status=JobStatus.DONE.value)
    r = client.post(f"/api/jobs/{job['id']}/hide")
    assert r.status_code == 400


def test_hide_foreign_not_done_409(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], owner_id="other-node",
                     status=JobStatus.QUEUED.value)
    r = client.post(f"/api/jobs/{job['id']}/hide")
    assert r.status_code == 409


def test_hide_unknown_job_404(client):
    assert client.post("/api/jobs/nope/hide").status_code == 404


def test_hide_emits_job_hidden_and_no_job_update(client, qm):
    job_id = _make_foreign_done(qm)
    events = []
    qm.bus.subscribe(events.append)
    qm.hide_job(job_id)
    types = [e["type"] for e in events]
    assert "job_hidden" in types
    # эхо репликации не должно возвращать скрытую карточку в UI
    qm._emit_job(job_id)
    assert "job_update" not in [e["type"] for e in events]


def test_hide_does_not_bump_rev(client, qm):
    # скрытие — ЛОКАЛЬНОЕ поле; bump rev тут означал бы правку чужой задачи
    # и войну ревизий с её настоящим владельцем (план Task 3, скорректирован)
    job_id = _make_foreign_done(qm)
    rev0 = qm.db.get_job(job_id)["rev"]
    qm.hide_job(job_id)
    assert qm.db.get_job(job_id)["rev"] == rev0


def test_owner_gate_precedes_scene_and_status_checks(client, qm):
    # гейт владельца ставится РАНЬШЕ 400 по сцене и 409 по статусу —
    # заодно снимает перенос из ревью 2026-07-23 (400 приходил раньше 409)
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], owner_id="other-node",
                     status=JobStatus.RENDERING.value)
    r = client.patch(f"/api/jobs/{job['id']}", json={"scene": "НетТакой"})
    assert r.status_code == 403


def test_patch_rejects_forbidden_flag(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    r = client.patch(f"/api/jobs/{job['id']}",
                     json={"extra_args": "--python-expr import os"})
    assert r.status_code == 400
    assert "--python-expr" in r.json()["detail"]


def test_patch_accepts_extra_args(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    r = client.patch(f"/api/jobs/{job['id']}", json={"extra_args": "--threads 8"})
    assert r.status_code == 200
    assert qm.db.get_job(job["id"])["extra_args"] == "--threads 8"


# --- находка финального ревью 2026-07-24: смена сцены у клона рвёт
# идентичность варианта (view_layer/camera держат смысл только при своей
# исходной сцене) ---

def _clone_scenes_json():
    return json.dumps([
        {"name": "SceneA", "frame_start": 1, "frame_end": 5, "camera": "CamA",
         "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
         "file_outputs": [], "composite_linked": True,
         "view_layers": [{"name": "L1", "use": True}, {"name": "L2", "use": False}],
         "cameras": ["CamA", "CamB"], "collections": []},
        {"name": "SceneB", "frame_start": 1, "frame_end": 4, "camera": "CamA",
         "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
         "file_outputs": [], "composite_linked": True,
         "view_layers": [{"name": "L1", "use": True}], "cameras": ["CamA"],
         "collections": []},
    ])


def _make_clone(client, qm, view_layer="L2", camera="CamB"):
    job = qm.db.create_job("C:/x.blend", "SceneA", 1, 5)
    qm.db.update_job(job["id"], scenes_json=_clone_scenes_json())
    r = client.post(f"/api/jobs/{job['id']}/variants",
                    json={"selections": [
                        {"scene": "SceneA", "view_layer": view_layer, "camera": camera}]})
    return r.json()["created"][0]


def test_patch_scene_change_rejected_for_clone_with_view_layer(client, qm):
    clone = _make_clone(client, qm, view_layer="L2", camera="CamA")
    # только view_layer держит идентичность (camera совпадает с дефолтной
    # сцены — реалистичный клон "смена только слоя")
    qm.db.update_job(clone["id"], camera=None)
    r = client.patch(f"/api/jobs/{clone['id']}", json={"scene": "SceneB"})
    assert r.status_code == 400
    assert "Смена сцены недоступна задаче-варианту" in r.json()["detail"]
    # сцена клона не изменилась
    assert qm.db.get_job(clone["id"])["scene"] == "SceneA"


def test_patch_scene_change_rejected_for_clone_with_camera_only(client, qm):
    clone = _make_clone(client, qm, view_layer="L2", camera="CamB")
    # только camera держит идентичность (view_layer снят вручную для теста —
    # проверяем, что гейт срабатывает от ЛЮБОГО из двух полей по отдельности)
    qm.db.update_job(clone["id"], view_layer=None)
    r = client.patch(f"/api/jobs/{clone['id']}", json={"scene": "SceneB"})
    assert r.status_code == 400
    assert "Смена сцены недоступна задаче-варианту" in r.json()["detail"]


def test_patch_scene_change_allowed_for_regular_job(client, qm):
    # регрессия: у обычной задачи (без view_layer/camera) смена сцены
    # по-прежнему работает как раньше
    job = qm.db.create_job("C:/x.blend", "SceneA", 1, 5)
    qm.db.update_job(job["id"], scenes_json=_clone_scenes_json())
    r = client.patch(f"/api/jobs/{job['id']}", json={"scene": "SceneB"})
    assert r.status_code == 200
    assert r.json()["scene"] == "SceneB"


def test_patch_clone_without_scene_change_allowed(client, qm):
    # PATCH клона БЕЗ смены сцены (например, диапазон кадров) — работает
    clone = _make_clone(client, qm, view_layer="L2", camera="CamB")
    r = client.patch(f"/api/jobs/{clone['id']}",
                     json={"frame_start": 2, "frame_end": 4})
    assert r.status_code == 200
    assert r.json()["frame_start"] == 2
    assert r.json()["frame_end"] == 4


# --- B5: POST /api/jobs/{id}/variants (роут поверх qm.create_variants) ---

def _variant_scenes_json():
    return json.dumps([
        {"name": "SceneA", "frame_start": 1, "frame_end": 5, "camera": "CamA",
         "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
         "file_outputs": [], "composite_linked": True,
         "view_layers": [{"name": "L1", "use": True}, {"name": "L2", "use": False}],
         "cameras": ["CamA", "CamB"], "collections": []},
    ])


def test_variants_endpoint_creates_clone(client, qm):
    job = qm.db.create_job("C:/x.blend", "SceneA", 1, 5)
    qm.db.update_job(job["id"], scenes_json=_variant_scenes_json())
    r = client.post(f"/api/jobs/{job['id']}/variants",
                    json={"selections": [
                        {"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}],
                        "collections": None})
    assert r.status_code == 200
    body = r.json()
    assert body["skipped"] == 0
    assert len(body["created"]) == 1
    assert body["created"][0]["view_layer"] == "L2"
    assert body["created"][0]["camera"] == "CamB"
    assert qm.db.get_job(job["id"])["bundle_id"] is not None


def test_variants_endpoint_404_unknown_job(client):
    r = client.post("/api/jobs/nope/variants", json={"selections": []})
    assert r.status_code == 404


def test_variants_endpoint_403_foreign_owner(client, qm):
    job = qm.db.create_job("C:/x.blend", "SceneA", 1, 5)
    qm.db.update_job(job["id"], owner_id="other-node",
                     scenes_json=_variant_scenes_json())
    r = client.post(f"/api/jobs/{job['id']}/variants",
                    json={"selections": [
                        {"scene": "SceneA", "view_layer": "L1", "camera": "CamA"}]})
    assert r.status_code == 403


def test_variants_endpoint_400_empty_selections(client, qm):
    job = qm.db.create_job("C:/x.blend", "SceneA", 1, 5)
    qm.db.update_job(job["id"], scenes_json=_variant_scenes_json())
    r = client.post(f"/api/jobs/{job['id']}/variants", json={"selections": []})
    assert r.status_code == 400


def test_variants_endpoint_diff_reports_skipped_on_repeat_call(client, qm):
    job = qm.db.create_job("C:/x.blend", "SceneA", 1, 5)
    qm.db.update_job(job["id"], scenes_json=_variant_scenes_json())
    sel = {"selections": [{"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}]}
    r1 = client.post(f"/api/jobs/{job['id']}/variants", json=sel)
    assert len(r1.json()["created"]) == 1
    r2 = client.post(f"/api/jobs/{job['id']}/variants", json=sel)
    body2 = r2.json()
    assert body2["created"] == []
    assert body2["skipped"] == 1


def _done_frame(qm, job_id, frame, path):
    qm.db.update_frame(job_id, frame, status="DONE", output_file=str(path),
                       started_at=1.0, finished_at=2.0)


def test_job_paths_returns_blend_and_dirs(client, qm, tmp_path):
    # I2: blend_path отдаётся, только если файл реально есть на диске —
    # иначе кнопка «Открыть blend» была бы тихим no-op
    blend = tmp_path / "x.blend"
    blend.write_bytes(b"BLEND")
    job = qm.db.create_job(str(blend), "S", 1, 3)
    r = client.get(f"/api/jobs/{job['id']}/paths")
    assert r.status_code == 200
    body = r.json()
    assert body["blend_path"] == str(blend)
    assert "output_dir" in body and "last_frame" in body


def test_job_paths_blend_path_null_when_file_missing(client, qm):
    # I2: несуществующий blend-файл — не тот же кейс, что «пути ещё не
    # загрузились»: кнопка должна быть неактивна по факту отсутствия файла
    job = qm.db.create_job("C:/x.blend", "S", 1, 3)
    assert client.get(f"/api/jobs/{job['id']}/paths").json()["blend_path"] is None


def test_job_paths_output_dir_null_when_dir_missing(client, qm):
    # I2: то же для папки вывода — output_dir_for отдаёт ВЫЧИСЛЕННЫЙ путь
    # независимо от того, существует ли он на диске
    job = qm.db.create_job("C:/x.blend", "S", 1, 3,
                           output_override="C:/rman-i2-missing-dir/")
    assert client.get(f"/api/jobs/{job['id']}/paths").json()["output_dir"] is None


def test_job_paths_last_frame_is_none_without_done_frames(client, qm):
    job = qm.db.create_job("C:/x.blend", "S", 1, 3)
    assert client.get(f"/api/jobs/{job['id']}/paths").json()["last_frame"] is None


def test_job_paths_last_frame_is_max_done_frame(client, qm, tmp_path):
    # last_frame — output_file DONE-кадра с МАКСИМАЛЬНЫМ номером, а не
    # последнего по времени завершения/записи в БД
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    job = qm.db.create_job("C:/x.blend", "S", 1, 3,
                           output_override=str(out_dir) + "/")
    _done_frame(qm, job["id"], 3, tmp_path / "f3.png")
    _done_frame(qm, job["id"], 1, tmp_path / "f1.png")
    body = client.get(f"/api/jobs/{job['id']}/paths").json()
    assert body["last_frame"] == str(tmp_path / "f3.png")
    assert Path(body["output_dir"]) == out_dir


def test_job_paths_uses_output_resolved_over_raw_template(client, qm, tmp_path):
    # B6 потребитель: роут /paths должен показывать РАСКРЫТУЮ папку вывода,
    # а не сырой шаблон с токенами — иначе кнопка «Открыть папку» открывала
    # бы несуществующий путь с буквальным "{scene}"
    out_dir = tmp_path / "resolved_out"
    out_dir.mkdir()
    job = qm.db.create_job("C:/x.blend", "S", 1, 3,
                           output_override="//never/{scene}/")
    qm.db.update_job(job["id"], output_resolved=str(out_dir) + "/")
    body = client.get(f"/api/jobs/{job['id']}/paths").json()
    assert Path(body["output_dir"]) == out_dir


def test_job_paths_404_for_unknown_job(client):
    assert client.get("/api/jobs/nope/paths").status_code == 404


def test_job_paths_log_path_none_when_log_file_missing(client, qm):
    # футер (Task 12) держит кнопку «весь лог» неактивной, пока файла нет
    job = qm.db.create_job("C:/x.blend", "S", 1, 3)
    assert client.get(f"/api/jobs/{job['id']}/paths").json()["log_path"] is None


def test_job_paths_log_path_points_at_data_dir_logs_when_file_exists(client, qm):
    job = qm.db.create_job("C:/x.blend", "S", 1, 3)
    logs = Path(qm.data_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_file = logs / f"{job['id']}.log"
    log_file.write_text("строка лога", encoding="utf-8")
    body = client.get(f"/api/jobs/{job['id']}/paths").json()
    assert body["log_path"] == str(log_file)


def test_preview_png_direct(client, qm, tmp_path):
    from PIL import Image
    job = qm.db.create_job("C:/x.blend", "S", 1, 2)
    png = tmp_path / "0001.png"
    Image.new("RGB", (8, 8), "red").save(png)
    _done_frame(qm, job["id"], 1, png)
    r = client.get(f"/api/jobs/{job['id']}/preview")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"


def test_preview_tga_converted_and_cached(client, qm, tmp_path):
    from PIL import Image
    job = qm.db.create_job("C:/x.blend", "S", 1, 2)
    tga = tmp_path / "0001.tga"
    Image.new("RGB", (1024, 600), "blue").save(tga)
    _done_frame(qm, job["id"], 1, tga)
    r = client.get(f"/api/jobs/{job['id']}/preview")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    import io
    from PIL import Image as I
    img = I.open(io.BytesIO(r.content))
    assert max(img.size) <= 512


def test_preview_exr_unsupported(client, qm, tmp_path):
    job = qm.db.create_job("C:/x.blend", "S", 1, 2)
    exr = tmp_path / "0001.exr"
    exr.write_bytes(b"\x76\x2f\x31\x01")
    _done_frame(qm, job["id"], 1, exr)
    r = client.get(f"/api/jobs/{job['id']}/preview")
    assert r.status_code == 415


def test_preview_no_frames(client, qm):
    job = qm.db.create_job("C:/x.blend", "S", 1, 2)
    r = client.get(f"/api/jobs/{job['id']}/preview")
    assert r.status_code == 404


def test_preview_prefers_blender_jpeg(client, qm, tmp_path):
    # Blender сам пишет previews/{job_id}_{frame}.jpg (Task 6) — при её наличии
    # /preview отдаёт JPEG сразу, даже если output_file кадра — EXR (иначе 415)
    job = qm.db.create_job("C:/x.blend", "S", 1, 2)
    exr = tmp_path / "0001.exr"
    exr.write_bytes(b"\x76\x2f\x31\x01")
    _done_frame(qm, job["id"], 1, exr)
    jpg = Path(qm.data_dir) / "previews" / f"{job['id']}_1.jpg"
    jpg.parent.mkdir(parents=True, exist_ok=True)
    jpg.write_bytes(b"\xff\xd8\xff")
    r = client.get(f"/api/jobs/{job['id']}/preview")
    assert r.status_code == 200
    assert r.content.startswith(b"\xff\xd8\xff")


def test_thumb_prefers_blender_jpeg(client, qm, tmp_path):
    job_id = qm.db.create_job("C:/x.blend", "S", 1, 2)["id"]
    exr = tmp_path / "0001.exr"
    exr.write_bytes(b"\x76\x2f\x31\x01")
    _done_frame(qm, job_id, 1, exr)
    jpg = Path(qm.data_dir) / "previews" / f"{job_id}_1.jpg"
    jpg.parent.mkdir(parents=True, exist_ok=True)
    jpg.write_bytes(b"\xff\xd8\xff")
    r = client.get(f"/api/jobs/{job_id}/frame/1/thumb")
    assert r.status_code == 200
    assert r.content.startswith(b"\xff\xd8\xff")


def test_preview_cache_invalidated_on_rerender(client, qm, tmp_path):
    from PIL import Image
    job = qm.db.create_job("C:/x.blend", "S", 1, 2)
    tga = tmp_path / "0001.tga"
    Image.new("RGB", (100, 100), "blue").save(tga)
    _done_frame(qm, job["id"], 1, tga)
    r1 = client.get(f"/api/jobs/{job['id']}/preview")
    assert r1.status_code == 200

    # кадр перерендерен: новый файл (другой размер) и более поздний finished_at
    Image.new("RGB", (50, 50), "green").save(tga)
    qm.db.update_frame(job["id"], 1, status="DONE", output_file=str(tga),
                       started_at=10.0, finished_at=20.0)
    r2 = client.get(f"/api/jobs/{job['id']}/preview")
    assert r2.status_code == 200
    assert r2.content != r1.content


def test_delete_job_clears_preview_cache(client, qm, tmp_path):
    from PIL import Image
    job = qm.db.create_job("C:/x.blend", "S", 1, 2)
    tga = tmp_path / "0001.tga"
    Image.new("RGB", (100, 100), "blue").save(tga)
    _done_frame(qm, job["id"], 1, tga)
    r = client.get(f"/api/jobs/{job['id']}/preview")
    assert r.status_code == 200
    previews_dir = Path(qm.data_dir) / "previews"
    assert any(previews_dir.glob(f"{job['id']}_*"))

    assert client.delete(f"/api/jobs/{job['id']}").status_code == 204
    assert not any(previews_dir.glob(f"{job['id']}_*"))


def test_job_out_output_path_falls_back_to_scene(client, qm):
    job = qm.db.create_job("C:/x.blend", "Shot", 1, 2)
    qm.db.update_job(job["id"],
                     scenes_json='[{"name":"Shot","frame_start":1,"frame_end":2,'
                                 '"camera":null,"engine":"CYCLES",'
                                 '"output_path":"C:/r/shot_####",'
                                 '"file_format":"PNG"}]')
    r = client.get(f"/api/jobs/{job['id']}")
    assert r.json()["output_path"] == "C:/r/shot_####"


def test_net_event_endpoint_applies_remote_job(client, qm):
    import time as _t
    job_row = {
        "id": "remotejob1", "blend_path": "C:/r.blend", "scene": "S",
        "frame_start": 1, "frame_end": 2, "blender_id": None,
        "output_override": None, "status": "QUEUED", "error": None,
        "created_at": _t.time(), "sort_order": 1.0, "scenes_json": None,
        "file_format": None, "engine": None, "owner_id": "zzz", "rev": 0,
        "manifest_json": None, "warnings_json": None,
    }
    r = client.post("/api/net/event", json={"type": "job_upsert", "job": job_row})
    assert r.status_code == 200
    assert qm.db.get_job("remotejob1")["owner_id"] == "zzz"


def test_net_snapshot_endpoint(client, qm):
    qm.db.create_job("C:/x.blend", "S", 1, 2)
    r = client.get("/api/net/snapshot")
    assert r.status_code == 200
    body = r.json()
    assert len(body["jobs"]) >= 1 and "tombstones" in body


def test_state_includes_peers(client, qm):
    qm.db.upsert_peer("node-x", "PC-X", "10.0.0.5", 8720, 0.0, "{}")
    r = client.get("/api/state")
    peers = r.json()["peers"]
    assert peers[0]["node_id"] == "node-x"
    assert peers[0]["online"] is False


def test_state_node_has_app_version(client):
    node = client.get("/api/state").json()["node"]
    assert node["app_version"] == config.APP_VERSION


def test_have_false_then_true_after_ingest(client, tmp_path):
    data = b"some file bytes"
    sha256 = hashlib.sha256(data).hexdigest()
    r = client.get(f"/api/net/have/{sha256}")
    assert r.status_code == 200
    assert r.json() == {"have": False, "size": None}

    src = tmp_path / "src.bin"
    src.write_bytes(data)
    client.app.state.cache.ingest(src)

    r = client.get(f"/api/net/have/{sha256}")
    assert r.status_code == 200
    assert r.json() == {"have": True, "size": len(data)}


def test_file_endpoint_404_when_not_cached(client):
    r = client.get("/api/net/file/" + "0" * 64)
    assert r.status_code == 404


def test_file_endpoint_serves_chunks(client, tmp_path):
    pattern = bytes(range(256))
    size = 9 * 1024 * 1024
    data = (pattern * (size // len(pattern) + 1))[:size]
    src = tmp_path / "big.bin"
    src.write_bytes(data)
    sha256 = client.app.state.cache.ingest(src)

    collected = bytearray()
    offset = 0
    while True:
        r = client.get(f"/api/net/file/{sha256}", params={"offset": offset})
        assert r.status_code == 200
        assert r.headers["X-Total-Size"] == str(size)
        chunk = r.content
        assert r.headers["X-Chunk-Size"] == str(len(chunk))
        if len(chunk) == 0:
            break
        collected.extend(chunk)
        offset += len(chunk)
        if offset >= size:
            break
    assert bytes(collected) == data

    # last chunk should be exactly 1 MB (9 MB = 2 * 4MB + 1MB)
    assert size - 2 * CHUNK_SIZE == 1024 * 1024

    # offset beyond total → empty body, X-Chunk-Size 0
    r = client.get(f"/api/net/file/{sha256}", params={"offset": size + 100})
    assert r.status_code == 200
    assert r.content == b""
    assert r.headers["X-Chunk-Size"] == "0"


def test_net_blender_packs_caches_and_404_for_unknown(tmp_path, qm):
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    exe = install_dir / "blender.exe"
    exe.write_bytes(b"fake-exe-bytes")
    (install_dir / "extra.txt").write_text("data", encoding="utf-8")
    fake_blenders = [{"id": "5.2.1", "version": "5.2.1", "path": str(exe)}]

    app = api.create_app(qm, get_blenders=lambda: fake_blenders,
                         rescan_blenders=lambda: fake_blenders)
    app.state.cache = FileCache(qm.db, tmp_path / "cache", limit_bytes=10 ** 9)
    app.state.blenders_dir = tmp_path / "blenders"
    with TestClient(app) as c:
        r = c.get("/api/net/blender/5.2")
        assert r.status_code == 200
        body = r.json()
        assert len(body["sha256"]) == 64
        assert body["size"] > 0
        assert app.state.cache.has(body["sha256"])

        zip_path = tmp_path / "blenders" / "blender-5.2.zip"
        assert zip_path.exists()
        mtime1 = zip_path.stat().st_mtime

        r2 = c.get("/api/net/blender/5.2")
        assert r2.status_code == 200
        assert r2.json()["sha256"] == body["sha256"]
        assert zip_path.stat().st_mtime == mtime1  # не переупаковано

        r3 = c.get("/api/net/blender/9.9")
        assert r3.status_code == 404


def test_net_blender_self_heals_missing_sidecar(tmp_path, qm):
    install_dir = tmp_path / "install2"
    install_dir.mkdir()
    exe = install_dir / "blender.exe"
    exe.write_bytes(b"fake-exe-bytes-2")
    fake_blenders = [{"id": "5.3.0", "version": "5.3.0", "path": str(exe)}]

    app = api.create_app(qm, get_blenders=lambda: fake_blenders,
                         rescan_blenders=lambda: fake_blenders)
    app.state.cache = FileCache(qm.db, tmp_path / "cache2", limit_bytes=10 ** 9)
    app.state.blenders_dir = tmp_path / "blenders2"
    with TestClient(app) as c:
        r1 = c.get("/api/net/blender/5.3")
        assert r1.status_code == 200
        sha1 = r1.json()["sha256"]
        assert app.state.cache.has(sha1)

        sha_path = tmp_path / "blenders2" / "blender-5.3.zip.sha256"
        assert sha_path.exists()
        sha_path.unlink()  # simulate crash window between pack and sidecar write

        r2 = c.get("/api/net/blender/5.3")
        assert r2.status_code == 200
        sha2 = r2.json()["sha256"]
        assert app.state.cache.has(sha2)  # self-healed, not a 500
        assert sha_path.exists()  # sidecar rewritten


def test_net_blender_self_heals_stale_sidecar_not_in_cache(tmp_path, qm):
    install_dir = tmp_path / "install3"
    install_dir.mkdir()
    exe = install_dir / "blender.exe"
    exe.write_bytes(b"fake-exe-bytes-3")
    fake_blenders = [{"id": "5.4.0", "version": "5.4.0", "path": str(exe)}]

    app = api.create_app(qm, get_blenders=lambda: fake_blenders,
                         rescan_blenders=lambda: fake_blenders)
    app.state.cache = FileCache(qm.db, tmp_path / "cache3", limit_bytes=10 ** 9)
    app.state.blenders_dir = tmp_path / "blenders3"
    with TestClient(app) as c:
        r1 = c.get("/api/net/blender/5.4")
        assert r1.status_code == 200

        sha_path = tmp_path / "blenders3" / "blender-5.4.zip.sha256"
        sha_path.write_text("0" * 64, encoding="utf-8")  # stale/corrupted sidecar

        r2 = c.get("/api/net/blender/5.4")
        assert r2.status_code == 200
        sha2 = r2.json()["sha256"]
        assert sha2 != "0" * 64
        assert app.state.cache.has(sha2)
        assert sha_path.read_text(encoding="utf-8").strip() == sha2


def test_have_recovers_via_owner_reingest_after_cache_evicted(client, qm, tmp_path):
    # #1: файл вытеснен из кэша (LRU и т.п.), но этот узел — владелец
    # задачи, чьи исходники на диске всё ещё дают тот же sha256: /have и
    # /file должны самолечиться, восстанавливая запись из исходника, а не
    # честно отвечать "нет"
    blend_dir = tmp_path / "proj"
    blend_dir.mkdir()
    blend = blend_dir / "scene.blend"
    blend.write_bytes(b"blend-bytes")
    dep = blend_dir / "texture.png"
    dep.write_bytes(b"texture-bytes")

    cache = client.app.state.cache
    sha_blend = cache.ingest(blend)
    sha_dep = cache.ingest(dep)
    manifest = [
        {"relpath": "scene.blend", "sha256": sha_blend, "size": blend.stat().st_size},
        {"relpath": "texture.png", "sha256": sha_dep, "size": dep.stat().st_size},
    ]
    job = qm.db.create_job(str(blend), "Scene", 1, 3)
    qm.db.update_job(job["id"], manifest_json=json.dumps(manifest))
    client.app.state.reingest = api.build_reingest(qm.db, cache)

    # simulate eviction: gone from both the index and disk
    qm.db.cache_delete(sha_dep)
    cache.path_of(sha_dep).unlink()
    assert cache.has(sha_dep) is False

    r = client.get(f"/api/net/have/{sha_dep}")
    assert r.status_code == 200
    assert r.json() == {"have": True, "size": dep.stat().st_size}
    assert cache.has(sha_dep) is True

    r2 = client.get(f"/api/net/file/{sha_dep}")
    assert r2.status_code == 200
    assert r2.content == b"texture-bytes"


def test_have_false_when_source_changed_since_manifest(client, qm, tmp_path):
    # #1: исходник изменился с момента анализа (другой sha256 теперь) —
    # reingest() честно отказывает, а не отдаёт содержимое под старым хэшем
    blend_dir = tmp_path / "proj2"
    blend_dir.mkdir()
    blend = blend_dir / "scene.blend"
    blend.write_bytes(b"blend-bytes")

    cache = client.app.state.cache
    sha_blend = cache.ingest(blend)
    manifest = [{"relpath": "scene.blend", "sha256": sha_blend, "size": blend.stat().st_size}]
    job = qm.db.create_job(str(blend), "Scene", 1, 3)
    qm.db.update_job(job["id"], manifest_json=json.dumps(manifest))
    client.app.state.reingest = api.build_reingest(qm.db, cache)

    qm.db.cache_delete(sha_blend)
    cache.path_of(sha_blend).unlink()
    blend.write_bytes(b"CHANGED CONTENT SINCE MANIFEST")

    r = client.get(f"/api/net/have/{sha_blend}")
    assert r.status_code == 200
    assert r.json() == {"have": False, "size": None}

    r2 = client.get(f"/api/net/file/{sha_blend}")
    assert r2.status_code == 404


def test_reingest_uses_packed_copy_for_manifest_head(client, qm, tmp_path):
    # спека автоупаковки: нулевой элемент манифеста упакованной задачи —
    # КОПИЯ, не оригинал; после вытеснения из кэша reingest обязан
    # восстановить именно копию (хэш оригинала не совпадает)
    blend_dir = tmp_path / "proj3"
    blend_dir.mkdir()
    blend = blend_dir / "scene.blend"
    blend.write_bytes(b"original-bytes")
    packed = tmp_path / "data" / "packed"
    packed.mkdir(parents=True)
    copy = packed / "job1.blend"
    copy.write_bytes(b"packed-bytes")

    cache = client.app.state.cache
    sha_copy = cache.ingest(copy)
    manifest = [{"relpath": copy.name, "sha256": sha_copy,
                 "size": copy.stat().st_size}]
    job = qm.db.create_job(str(blend), "Scene", 1, 3)
    qm.db.update_job(job["id"], manifest_json=json.dumps(manifest),
                     packed_blend_path=str(copy))
    client.app.state.reingest = api.build_reingest(qm.db, cache)

    qm.db.cache_delete(sha_copy)
    cache.path_of(sha_copy).unlink()
    assert cache.has(sha_copy) is False

    r = client.get(f"/api/net/have/{sha_copy}")
    assert r.status_code == 200
    assert r.json() == {"have": True, "size": copy.stat().st_size}
    assert cache.has(sha_copy) is True


def test_net_file_negative_offset_rejected(client, qm, tmp_path):
    f = tmp_path / "x.bin"
    f.write_bytes(b"data")
    sha = client.app.state.cache.ingest(f)
    r = client.get(f"/api/net/file/{sha}?offset=-5")
    assert r.status_code == 422


def test_net_frame_delivery_roundtrip(client, qm, tmp_path):
    out_dir = tmp_path / "delivered"
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3,
                           output_override=str(out_dir / "frame_####"))
    # qm-фикстура не задаёт node_id (None) — задача без owner_id (тоже None)
    # своя для неё по тому же правилу, что и в _next_job
    qm.db.update_job(job["id"], file_format="PNG")

    data = b"raw frame bytes"
    sha256 = hashlib.sha256(data).hexdigest()
    r = client.post(f"/api/net/frame/{job['id']}/2",
                    params={"sha256": sha256, "node_id": "worker-a"},
                    content=data)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "duplicate" not in body

    frame = next(f for f in qm.db.frames(job["id"]) if f["frame"] == 2)
    assert frame["status"] == "DONE"
    assert frame["node_id"] == "worker-a"
    out_file = Path(frame["output_file"])
    assert out_file.exists()
    assert out_file.read_bytes() == data
    assert out_file.name == "frame_0002.png"


def test_net_frame_delivery_wrong_owner_409(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], owner_id="some-other-node")

    data = b"bytes"
    sha256 = hashlib.sha256(data).hexdigest()
    r = client.post(f"/api/net/frame/{job['id']}/1",
                    params={"sha256": sha256, "node_id": "worker-a"},
                    content=data)
    assert r.status_code == 409


def test_net_frame_delivery_missing_job_404(client):
    data = b"bytes"
    sha256 = hashlib.sha256(data).hexdigest()
    r = client.post("/api/net/frame/no-such-job/1",
                    params={"sha256": sha256, "node_id": "worker-a"},
                    content=data)
    assert r.status_code == 404


def test_net_frame_generation_rejects_old_result_and_accepts_current(client, qm, tmp_path):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3,
                           output_override=str(tmp_path / "generation" / "frame_####"))
    qm.db.update_job(job["id"], file_format="PNG")
    qm.db.update_frame(job["id"], 1, status="DONE")
    assert qm.db.reset_frame_if_done(job["id"], 1, status="PENDING", output_file=None)
    data = b"current image"
    params = {"sha256": hashlib.sha256(data).hexdigest(), "node_id": "worker"}
    old = client.post(f"/api/net/frame/{job['id']}/1", params=params, content=data)
    assert old.status_code == 200
    assert old.json() == {"ok": True, "duplicate": True, "stale": True}
    assert qm.db.get_frame(job["id"], 1)["status"] == "PENDING"
    current = client.post(f"/api/net/frame/{job['id']}/1",
                          params={**params, "generation": 1}, content=data)
    assert current.status_code == 200 and current.json()["ok"]
    row = qm.db.get_frame(job["id"], 1)
    assert row["generation"] == 1 and row["status"] == "DONE"
    assert Path(row["output_file"]).read_bytes() == data


def test_net_frame_negative_generation_rejected(client):
    response = client.post("/api/net/frame/job/1",
                           params={"sha256": "x", "node_id": "worker", "generation": -1},
                           content=b"x")
    assert response.status_code == 422


def test_net_thumb_stores_file(client, qm):
    r = client.post("/api/net/thumb/JOB1/7", content=b"\xff\xd8\xff")
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    assert (Path(qm.data_dir) / "previews" / "JOB1_7.jpg").read_bytes().startswith(
        b"\xff\xd8\xff")


def test_net_thumb_rejects_oversized_body(client):
    big = b"x" * (2 * 1024 * 1024 + 1)
    r = client.post("/api/net/thumb/JOB2/1", content=big)
    assert r.status_code == 413


def test_net_render_sets_render_on(client):
    r = client.post("/api/net/render", json={"on": True})
    assert r.status_code == 200
    assert r.json() == {"on": True}
    assert client.get("/api/state").json()["render_on"] is True


def test_net_render_refused_in_local_mode(client, tmp_path):
    # локальный режим = узел не участвует в сети, входящие команды тоже не берём
    (tmp_path / "settings.json").write_text(
        json.dumps({"net_online": False}), encoding="utf-8")
    r = client.post("/api/net/render", json={"on": True})
    assert r.status_code == 403
    assert client.get("/api/state").json()["render_on"] is False


class _StubTransport:
    """Подменный транспорт: считает вызовы, умеет бросать заданную ошибку."""

    def __init__(self, result=True, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def set_peer_render(self, peer, on):
        self.calls.append((peer["node_id"], on))
        if self.error:
            raise self.error
        return self.result


def _add_peer(qm, node_id="N2", last_seen=None):
    qm.db.upsert_peer(node_id, "PC2", "10.0.0.5", 8720,
                      time.time() if last_seen is None else last_seen,
                      json.dumps({"render_on": False}))


def test_peer_render_unknown_peer_404(client):
    assert client.post("/api/peers/nope/render", json={"on": True}).status_code == 404


def test_peer_render_offline_peer_503(client, qm):
    _add_peer(qm, last_seen=time.time() - 60)
    # рабочий транспорт обязателен: без него ветка «Сеть недоступна» вернула бы
    # те же 503, и тест проходил бы даже с удалённым гейтом свежести
    client.app.state.net.transport = _StubTransport(result=True)
    r = client.post("/api/peers/N2/render", json={"on": True})
    assert r.status_code == 503
    assert r.json()["detail"] == "Узел офлайн"
    assert client.app.state.net.transport.calls == []  # до пира не дошли


def test_peer_render_forwards_to_peer(client, qm):
    _add_peer(qm)
    stub = _StubTransport(result=True)
    client.app.state.net.transport = stub
    r = client.post("/api/peers/N2/render", json={"on": True})
    assert r.status_code == 200
    assert r.json() == {"on": True}
    assert stub.calls == [("N2", True)]


def test_peer_render_transport_failure_502(client, qm):
    from rman.net.http_transport import PeerError
    _add_peer(qm)
    client.app.state.net.transport = _StubTransport(error=PeerError(0, "нет связи"))
    assert client.post("/api/peers/N2/render", json={"on": True}).status_code == 502


def test_peer_render_propagates_target_403(client, qm):
    from rman.net.http_transport import PeerError
    _add_peer(qm)
    client.app.state.net.transport = _StubTransport(
        error=PeerError(403, "Узел в локальном режиме"))
    r = client.post("/api/peers/N2/render", json={"on": True})
    assert r.status_code == 403
    assert "локальном" in r.json()["detail"]


def test_peer_render_target_5xx_becomes_502(client, qm):
    from rman.net.http_transport import PeerError
    _add_peer(qm)
    client.app.state.net.transport = _StubTransport(
        error=PeerError(500, "Внутренняя ошибка"))
    r = client.post("/api/peers/N2/render", json={"on": True})
    assert r.status_code == 502


def test_peer_render_target_404_becomes_localized_502(client, qm):
    from rman.net.http_transport import PeerError
    _add_peer(qm)
    client.app.state.net.transport = _StubTransport(
        error=PeerError(404, "Not Found"))
    r = client.post("/api/peers/N2/render", json={"on": True})
    assert r.status_code == 502
    assert r.json()["detail"] == "Узел не поддерживает удалённое управление"


def test_job_log_returns_only_the_tail(client, qm, tmp_path):
    # лог опрашивается каждые 2 с; на часовом рендере он вырастает до десятков МБ
    job = qm.db.create_job(str(_blend(tmp_path)), "Scene", 1, 1)
    logs = Path(qm.data_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{job['id']}.log").write_text(
        "".join(f"line-{i:05d}\n" for i in range(5000)), encoding="utf-8")
    r = client.get(f"/api/jobs/{job['id']}/log", params={"tail_bytes": 200})
    assert r.status_code == 200
    assert len(r.text) <= 200
    assert "line-04999" in r.text, "хвост должен быть концом файла"
    assert "line-00000" not in r.text
    assert not r.text.startswith("ine-"), "обрезанная первая строка отбрасывается"


def test_job_log_returns_whole_file_when_smaller_than_tail(client, qm, tmp_path):
    job = qm.db.create_job(str(_blend(tmp_path)), "Scene", 1, 1)
    logs = Path(qm.data_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{job['id']}.log").write_bytes("короткий лог\n".encode("utf-8"))
    assert client.get(f"/api/jobs/{job['id']}/log").text == "короткий лог\n"


def test_resolve_blender_errors_instead_of_silently_switching_version():
    # молча отрендерить задачу под Blender 3.6 в 5.2 = тихо испортить результат
    installed = [{"id": "5.2.1", "version": "5.2.1", "path": "C:/b52/blender.exe"}]
    resolve = api.resolve_blender_path

    assert resolve(installed, "5.2.1") == "C:/b52/blender.exe"   # точное совпадение id
    assert resolve(installed, "5.2.9") == "C:/b52/blender.exe"   # тот же maj.min — годится
    assert resolve(installed, None) == "C:/b52/blender.exe"      # версия не задана
    with pytest.raises(RuntimeError, match="3.6"):
        resolve(installed, "3.6.0")
    with pytest.raises(RuntimeError, match="ни один"):
        resolve([], None)


def test_patch_force_network_owner_only_and_visible_in_job_out(client, qm):
    # спека 2026-09-21: галочка «всё равно по сети» — обычное поле PATCH:
    # владелец может, чужую задачу — 403, в выдаче — bool
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    r = client.patch(f"/api/jobs/{job['id']}", json={"force_network": True})
    assert r.status_code == 200
    assert r.json()["force_network"] is True
    assert qm.db.get_job(job["id"])["force_network"] == 1
    r = client.patch(f"/api/jobs/{job['id']}", json={"force_network": False})
    assert r.json()["force_network"] is False
    qm.db.update_job(job["id"], owner_id="other-node")
    r = client.patch(f"/api/jobs/{job['id']}", json={"force_network": True})
    assert r.status_code == 403


# --- спека 2026-09-21: диагностика (логи) и деплой по сети ---

def test_net_logs_returns_zip_bundle(client, tmp_path):
    import io
    import zipfile
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "logs" / "app.log").write_text("hello", encoding="utf-8")
    r = client.get("/api/net/logs")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert "logs/app.log" in z.namelist()
        meta = json.loads(z.read("node.json"))
        assert meta["node_id"] == "test-node"
        assert meta["app_version"] == config.APP_VERSION


def test_put_settings_debug_log_applies_level(client):
    import logging
    from rman import applog
    r = client.put("/api/settings", json={"debug_log": True})
    assert r.status_code == 200 and r.json()["debug_log"] is True
    assert applog.log.level == logging.DEBUG
    client.put("/api/settings", json={"debug_log": False})
    assert applog.log.level == logging.INFO


def test_logs_collect_self_and_peer_with_error(client, qm, tmp_path, monkeypatch):
    import zipfile
    from rman import api as api_mod
    qm.db.upsert_peer("peer-1", "RenderBox", "10.0.0.5", 8720, time.time(), "{}")
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "logs" / "app.log").write_text("self log", encoding="utf-8")

    def fake_get(url, timeout):
        raise ConnectionError("нет связи")
    monkeypatch.setattr(api_mod.httpx, "get", fake_get)
    r = client.post("/api/logs/collect", json={"node_ids": ["test-node", "peer-1"]})
    assert r.status_code == 200, r.text
    body = r.json()
    path = Path(body["path"])
    assert path.exists() and path.parent == tmp_path / "log-bundles"
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
    assert any(n.endswith("/logs/app.log") for n in names)
    assert "RenderBox/ERROR.txt" in names
    ok = {x["node_id"]: x["ok"] for x in body["results"]}
    assert ok == {"test-node": True, "peer-1": False}


def test_logs_collect_unknown_node_404_and_empty_400(client):
    assert client.post("/api/logs/collect", json={"node_ids": []}).status_code == 400
    assert client.post("/api/logs/collect", json={"node_ids": ["nope"]}).status_code == 404


def test_net_update_not_frozen_400(client):
    r = client.post("/api/net/update?sha256=00&version=1", content=b"MZ")
    assert r.status_code == 400
    assert "exe" in r.json()["detail"]


def test_net_update_rendering_409(client, qm, tmp_path, monkeypatch):
    import hashlib
    from rman import updater
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZold")
    monkeypatch.setattr(updater, "exe_path", lambda: exe)
    qm._active_job_id = "busy"
    try:
        payload = b"MZ" + b"\0" * (1024 * 1024 + 1)
        r = client.post(
            f"/api/net/update?sha256={hashlib.sha256(payload).hexdigest()}&version=9",
            content=payload)
        assert r.status_code == 409
        assert exe.read_bytes() == b"MZold"
    finally:
        qm._active_job_id = None


def test_net_update_bad_sha_400_keeps_exe(client, tmp_path, monkeypatch):
    from rman import updater
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZold")
    monkeypatch.setattr(updater, "exe_path", lambda: exe)
    payload = b"MZ" + b"\0" * (1024 * 1024 + 1)
    r = client.post("/api/net/update?sha256=" + "00" * 32, content=payload)
    assert r.status_code == 400
    assert exe.read_bytes() == b"MZold"


def test_net_update_success_swaps_and_relaunches(client, qm, tmp_path, monkeypatch):
    import hashlib
    from rman import updater
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZold")
    monkeypatch.setattr(updater, "exe_path", lambda: exe)
    spawned = []
    class _P:
        pid = 1

        def poll(self):
            return None
    monkeypatch.setattr(updater, "spawn_relauncher",
                        lambda e, pid=None: (spawned.append(e), _P())[1])
    # выход процесса — в фоновом потоке через 1 с; в тесте его глушим
    client.app.state.exit_process = lambda: None  # поток выхода — no-op
    payload = b"MZ" + b"\0" * (1024 * 1024 + 1)
    r = client.post(
        f"/api/net/update?sha256={hashlib.sha256(payload).hexdigest()}&version=9.9",
        content=payload)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "version": "9.9"}
    assert exe.read_bytes() == payload
    assert spawned == [exe]


def test_deploy_not_frozen_400(client):
    r = client.post("/api/deploy", json={"node_ids": ["test-node"]})
    assert r.status_code == 400


def test_deploy_sends_to_peers_then_self(client, qm, tmp_path, monkeypatch):
    from rman import api as api_mod, updater
    exe = tmp_path / "OctoRender.exe"
    payload = b"MZ" + b"\0" * (1024 * 1024 + 1)
    exe.write_bytes(payload)
    monkeypatch.setattr(updater, "exe_path", lambda: exe)
    monkeypatch.setattr(updater, "is_onefile", lambda: True)
    class _P:
        pid = 1

        def poll(self):
            return None
    monkeypatch.setattr(updater, "spawn_relauncher", lambda e, pid=None: _P())
    client.app.state.exit_process = lambda: None  # поток выхода — no-op
    qm.db.upsert_peer("peer-ok", "Box1", "10.0.0.5", 8720, time.time(), "{}")
    qm.db.upsert_peer("peer-busy", "Box2", "10.0.0.6", 8720, time.time(), "{}")
    calls = []

    class Resp:
        def __init__(self, status, body):
            self.status_code = status
            self._body = body
            self.text = json.dumps(body)

        def json(self):
            return self._body

    def fake_post(url, content, timeout, auth=None):
        calls.append(url)
        if "10.0.0.6" in url:
            return Resp(409, {"detail": "узел сейчас рендерит — обновление отложено"})
        return Resp(200, {"ok": True})
    monkeypatch.setattr(api_mod.httpx, "post", fake_post)
    r = client.post("/api/deploy", json={"node_ids": ["test-node", "peer-ok", "peer-busy"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == config.APP_VERSION
    by = {x["node_id"]: x for x in body["results"]}
    assert by["peer-ok"]["ok"] is True
    assert by["peer-busy"]["ok"] is False and "рендерит" in by["peer-busy"]["error"]
    assert by["test-node"]["ok"] is True and by["test-node"].get("restarting") is True
    # «эта машина» — последней в списке результатов
    assert body["results"][-1]["node_id"] == "test-node"
    assert len(calls) == 2 and all("sha256=" in u for u in calls)


def test_deploy_onedir_400(client, tmp_path, monkeypatch):
    # onedir-exe без _internal на приёмнике не запустится — рассылаем только onefile
    from rman import updater
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(updater, "exe_path", lambda: exe)
    monkeypatch.setattr(updater, "is_onefile", lambda: False)
    r = client.post("/api/deploy", json={"node_ids": ["test-node"]})
    assert r.status_code == 400
    assert "onefile" in r.json()["detail"]


def test_patch_force_network_allowed_while_rendering(client, qm):
    job = qm.db.create_job("C:/x.blend", "Scene", 1, 3)
    qm.db.update_job(job["id"], status=JobStatus.RENDERING.value)
    r = client.patch(f"/api/jobs/{job['id']}", json={"force_network": True})
    assert r.status_code == 200
    assert qm.db.get_job(job["id"])["force_network"] == 1
    # а обычные поля во время рендера по-прежнему 409
    r = client.patch(f"/api/jobs/{job['id']}", json={"frame_end": 2})
    assert r.status_code == 409


@pytest.fixture
def github_build(client, tmp_path, monkeypatch):
    import httpx
    from rman import updater
    payload = b"MZ" + b"x" * (1024 * 1024)
    sha = hashlib.sha256(payload).hexdigest()
    url = "https://github.com/olegsubdiv/octorender/releases/download/v0.9.9-beta/OctoRender.exe"
    release = {"tag_name": "v0.9.9-beta", "prerelease": True, "draft": False,
               "assets": [{"name": "OctoRender.exe", "state": "uploaded", "size": len(payload),
                           "digest": "sha256:" + sha, "browser_download_url": url}]}
    service = client.app.state.release_updates
    monkeypatch.setattr(service, "current", "0.9.8-beta")
    settings = service.settings
    monkeypatch.setattr(service, "settings", lambda: {**settings(), "update_prereleases": True})
    monkeypatch.setattr(service, "supported", lambda: True)
    service.client_factory = lambda **kw: httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=[release]) if request.url.host == "api.github.com"
        else httpx.Response(200, content=payload)), **kw)
    monkeypatch.setattr(updater, "is_onefile", lambda: True)
    exe = tmp_path / "OctoRender.exe"
    exe.write_bytes(b"MZ-old")
    monkeypatch.setattr(updater, "exe_path", lambda: exe)
    client.app.state.exit_process = lambda: None
    assert client.post("/api/updates/check").json()["status"] == "available"
    return exe, payload, sha


def test_github_check_exposes_status_in_state_without_download_fields(client, github_build):
    status = client.get("/api/updates").json()
    assert status["release"]["version"] == "0.9.9-beta"
    assert "sha256" not in status["release"] and "url" not in status["release"]
    assert client.get("/api/state").json()["updates"] == status


def test_github_install_swaps_and_prevents_render_during_restart(client, qm, github_build, monkeypatch):
    from rman import updater
    exe, payload, _ = github_build
    monkeypatch.setattr(updater, "spawn_relauncher", lambda path: type("P", (), {"pid": 42, "poll": lambda self: None})())
    qm.set_render_on(True)
    result = client.post("/api/updates/install")
    assert result.status_code == 200 and result.json()["status"] == "restarting"
    assert exe.read_bytes() == payload and updater.old_path(exe).read_bytes() == b"MZ-old"
    assert not qm.render_on
    assert client.post("/api/render", json={"on": True}).status_code == 409
    assert client.post("/api/net/render", json={"on": True}).status_code == 409
    assert client.post("/api/updates/install").status_code == 409
    assert client.post("/api/updates/check").json()["status"] == "restarting"
    assert client.get("/api/updates").json()["status"] == "restarting"
    assert qm._stopped


def test_github_install_rechecks_idle_after_downloading(client, qm, github_build, monkeypatch):
    exe, payload, sha = github_build

    def download():
        qm._active_job_id = "started-while-downloading"
        return payload, sha, "0.9.9-beta"

    monkeypatch.setattr(client.app.state.release_updates, "download", download)
    result = client.post("/api/updates/install")
    assert result.status_code == 409
    assert exe.read_bytes() == b"MZ-old"


def test_github_install_launcher_failure_restores_original_exe(client, github_build, monkeypatch):
    from rman import updater
    exe, _, _ = github_build

    def failed(path):
        raise OSError("cannot start helper")

    monkeypatch.setattr(updater, "spawn_relauncher", failed)
    assert client.post("/api/updates/install").status_code == 409
    assert exe.read_bytes() == b"MZ-old"
