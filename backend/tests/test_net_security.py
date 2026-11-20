import hashlib
import io
import json
import time
import zipfile
from pathlib import Path
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from rman import api, config, diag
from rman.db import Database
from rman.net.delivery import DeliveryQueue
from rman.net.discovery import Discovery
from rman.net.identity import PROTOCOL, get_node_id
from rman.net.security import (FarmAuth, install_network_guard, signed_headers,
    sign_announcement, peer_compatible, peer_auth_tag, peer_for_ui)
from rman.queue_manager import QueueManager

@pytest.fixture
def secret(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    config.save_settings({**config.DEFAULT_SETTINGS, "farm_secret": "test-farm-secret"})
    return "test-farm-secret"

@pytest.fixture
def guarded(secret):
    app = FastAPI()
    @app.api_route("/api/net/echo", methods=["GET", "POST"])
    async def echo(request: Request):
        return {"body": (await request.body()).decode(), "query": request.url.query}
    @app.get("/api/settings")
    def settings():
        return config.load_settings()
    @app.websocket("/ws")
    async def ws(socket):
        await socket.accept()
        await socket.send_json({"ok": True})
    install_network_guard(app)
    return app

def lan(app):
    return TestClient(app, base_url="http://127.0.0.1:8720", client=("10.0.0.5", 1234))

def signed_client(app):
    receiver = lan(app)
    def forward(request):
        return receiver.request(request.method, str(request.url), content=request.content, headers=request.headers)
    return httpx.Client(transport=httpx.MockTransport(forward), auth=FarmAuth())

@pytest.mark.parametrize("path", ["event", "snapshot", "render", "have/a", "file/a", "blender/5.2", "frame/a/1", "thumb/a/1", "logs", "update", "status"])
def test_all_net_endpoints_reject_unsigned(guarded, path):
    assert lan(guarded).post("/api/net/" + path).status_code == 403

def test_body_uri_method_binding_and_replay(guarded, secret):
    client = lan(guarded)
    url = "http://127.0.0.1:8720/api/net/echo?frame=7"
    headers = signed_headers("POST", url, b"original", secret)
    assert client.post(url, content=b"changed", headers=headers).status_code == 403
    assert client.post(url.replace("=7", "=8"), content=b"original", headers=headers).status_code == 403
    assert client.request("GET", url, content=b"original", headers=headers).status_code == 403
    headers = signed_headers("POST", url, b"original", secret)
    assert client.post(url, content=b"original", headers=headers).status_code == 200
    assert client.post(url, content=b"original", headers=headers).status_code == 403

@pytest.mark.parametrize("stamp", [0, float("nan"), float("inf"), -float("inf")])
def test_expired_or_nonfinite_timestamp(guarded, secret, stamp):
    url = "http://127.0.0.1:8720/api/net/echo"
    assert lan(guarded).get(url, headers=signed_headers("GET", url, secret=secret, timestamp=stamp)).status_code == 403

def test_secret_rotation_and_explicit_protocol(guarded, secret):
    url = "http://127.0.0.1:8720/api/net/echo"
    config.save_settings({"farm_secret": "new-secret"})
    assert lan(guarded).get(url, headers=signed_headers("GET", url, secret=secret)).status_code == 403
    headers = signed_headers("GET", url)
    headers["X-Octo-Protocol"] = "999"
    assert lan(guarded).get(url, headers=headers).status_code == 409
    with signed_client(guarded) as client:
        assert client.get(url).status_code == 200

def test_empty_secret_legacy_access_still_gates_protocol(guarded):
    config.save_settings({"farm_secret": ""})
    assert lan(guarded).get("/api/net/echo", headers={"X-Octo-Protocol": str(PROTOCOL)}).status_code == 200
    assert lan(guarded).get("/api/net/echo").status_code == 409

@pytest.mark.parametrize("path", ["/api/settings", "/api/state", "/api/deploy", "/"])
def test_lan_local_surface_forbidden_even_with_signature(guarded, path):
    url = "http://127.0.0.1:8720" + path
    assert lan(guarded).get(url, headers=signed_headers("GET", url)).status_code == 403
    assert lan(guarded).get(url, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403

def test_local_ui_origin_rebinding_and_websocket(guarded):
    client = TestClient(guarded, base_url="http://127.0.0.1:8720", client=("127.0.0.1", 1234))
    assert client.get("/api/settings").status_code == 200
    for headers in [{"Origin": "http://evil.example"}, {"Host": "evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}]:
        assert client.get("/api/settings", headers=headers).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with lan(guarded).websocket_connect("/ws"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"Origin": "http://evil.example"}):
            pass

def test_signed_response_and_forged_reply(guarded):
    with signed_client(guarded) as client:
        response = client.post("http://127.0.0.1:8720/api/net/echo?q=1", content=b"frame-data")
        assert response.json()["body"] == "frame-data"
        assert response.headers["x-octo-response-signature"]
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True})), auth=FarmAuth()) as client:
        with pytest.raises(httpx.HTTPError, match="Подпись"):
            client.get("http://127.0.0.1:8720/api/net/echo")

def announce(payload):
    seen = []
    discovery = Discovery("self", 8722, lambda: {}, lambda p, ip: seen.append(p))
    class Receiver:
        packet = True
        def recvfrom(self, limit):
            if self.packet:
                self.packet = False
                return json.dumps(payload).encode(), ("10.0.0.5", 8722)
            raise OSError()
    discovery._rx = Receiver()
    discovery._listen_loop()
    return seen

def test_discovery_requires_verified_signature_reports_old_nodes(secret):
    payload = {"proto": PROTOCOL, "node_id": "peer", "name": "PC", "api_port": 8720}
    good = announce(sign_announcement(payload, secret))[0]
    assert good["compatible"] is True and good["authenticated"] is True
    bad = announce(sign_announcement(payload, "wrong-code"))[0]
    assert bad["compatible"] is False and bad["authenticated"] is False
    old = announce({**payload, "proto": 1})[0]
    assert old["compatible"] is False and old["compatibility_reason"]
    assert not announce(["invalid-payload"])

def test_cached_peers_and_secret_rotation_gate(secret):
    status = {"protocol_version": PROTOCOL, "compatible": True, "auth_tag": peer_auth_tag(secret)}
    peer = {"node_id": "peer", "status_json": json.dumps(status)}
    assert peer_compatible(peer)
    assert not peer_compatible({"node_id": "legacy", "status_json": "{}"})
    config.save_settings({"farm_secret": "changed"})
    assert not peer_compatible(peer)
    assert json.loads(peer_for_ui(peer)["status_json"])["compatible"] is False

def test_new_install_code_existing_install_unprotected(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    get_node_id()
    assert len(config.load_settings()["farm_secret"]) >= 32
    config.save_settings({"node_id": "existing"})
    get_node_id()
    assert config.load_settings()["farm_secret"] == ""

def test_log_bundle_does_not_disclose_secret(secret, tmp_path):
    with zipfile.ZipFile(io.BytesIO(diag.build_log_bundle(tmp_path, {}))) as bundle:
        assert b"farm_secret" not in bundle.read("settings.json")
        assert secret.encode() not in bundle.read("settings.json")

def test_signed_delivery_preserves_render_times_and_generation(secret, tmp_path):
    db = Database(tmp_path / "owner.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path, node_id="owner", resolve_blender=lambda bid: "blender")
    job = db.create_job("scene.blend", "Scene", 1, 1)
    db.update_job(job["id"], owner_id="owner", output_override=str(tmp_path / "render") + "/")
    db.replace_frames(job["id"], 1, 1)
    start, finish = time.time() - 200, time.time() - 100
    worker_db = Database(tmp_path / "worker.sqlite3")
    worker_db.insert_job_row(db.get_job(job["id"]))
    worker_db.update_frame(job["id"], 1, status="DONE", started_at=start, finished_at=finish, node_id="worker")
    app = api.create_app(qm, lambda: [], lambda: [])
    install_network_guard(app)
    path = tmp_path / "frame.png"
    path.write_bytes(b"rendered-frame")
    with signed_client(app) as http:
        delivery = DeliveryQueue(worker_db, tmp_path, "worker", http=http)
        delivery.add(job["id"], 1, path, {"address": "127.0.0.1", "api_port": 8720})
        assert delivery.pump() == 1
    frame = db.get_frame(job["id"], 1)
    assert frame["delivered"] == 1 and frame["generation"] == 0
    assert frame["started_at"] == start and frame["finished_at"] == finish
    assert Path(frame["output_file"]).read_bytes() == b"rendered-frame"
    db.conn.close()

@pytest.mark.asyncio
async def test_invalid_envelope_rejected_before_reading_body(guarded):
    from rman.net.security import NetworkGuard
    async def do_not_read():
        raise AssertionError("Unauthenticated body must not be read")
    messages = []
    async def send(message):
        messages.append(message)
    scope = {"type": "http", "path": "/api/net/update", "raw_path": b"/api/net/update",
             "method": "POST", "query_string": b"", "client": ("10.0.0.5", 1234),
             "headers": [(b"x-octo-protocol", str(PROTOCOL).encode()),
                         (b"x-octo-signature", b"0" * 64),
                         (b"x-octo-nonce", b"0" * 32),
                         (b"x-octo-time", str(time.time()).encode()),
                         (b"x-octo-content-sha256", b"0" * 64)]}
    await NetworkGuard(guarded)(scope, do_not_read, send)
    assert messages[0]["status"] == 403


@pytest.mark.parametrize("age", [0, 11, 70])
def test_unsigned_discovery_cannot_overwrite_verified_peer(secret, age):
    from rman.net.security import accept_announcement
    peer = {"last_seen": time.time() - age, "status_json": json.dumps({
        "protocol_version": PROTOCOL, "compatible": True, "auth_tag": peer_auth_tag(secret)})}
    assert not accept_announcement(peer, {"authenticated": False}, time.time())
    assert accept_announcement(peer, {"authenticated": True}, time.time())
    assert accept_announcement(None, {"authenticated": False}, time.time())


def test_cached_incompatible_peer_not_sent_event_or_frame(secret, monkeypatch, tmp_path):
    from rman.net.http_transport import HttpTransport
    peer = {"node_id": "old", "address": "10.0.0.5", "api_port": 8720,
            "last_seen": time.time(), "status_json": "{}"}
    class DB:
        def peers(self):
            return [peer]
    calls = []
    def no_post(*args, **kwargs):
        calls.append((args, kwargs))
    monkeypatch.setattr(httpx, "post", no_post)
    transport = HttpTransport(DB())
    transport._post_event(peer, {"type": "bad"})
    assert calls == []
    assert transport.fetch_snapshot(peer) is None
    path = tmp_path / "pending.png"
    path.write_bytes(b"frame")
    queue = DeliveryQueue(None, tmp_path, "self", resolve_peer=lambda old: None)
    queue.add("job", 1, path, peer)
    assert queue.pump() == 0 and path.exists()
    transport._pool.shutdown()


def test_two_asgi_peers_sync_and_signed_event(secret, monkeypatch, tmp_path):
    from rman.net.http_transport import HttpTransport
    from rman.net.service import NetworkService
    from rman.net import replication
    def node(nid):
        db = Database(tmp_path / f"{nid}.sqlite3")
        qm = QueueManager(db, data_dir=tmp_path / nid, node_id=nid, resolve_blender=lambda b: "blender")
        transport = HttpTransport(db)
        service = NetworkService(db, qm, nid, transport)
        app = api.create_app(qm, lambda: [], lambda: [])
        app.state.net = service
        install_network_guard(app)
        return db, service, app
    db_a, net_a, app_a = node("a")
    db_b, net_b, app_b = node("b")
    status = json.dumps({"protocol_version": PROTOCOL, "compatible": True, "auth_tag": peer_auth_tag(secret)})
    db_b.upsert_peer("a", "A", "127.0.0.1", 8720, time.time(), status)
    db_a.upsert_peer("b", "B", "127.0.0.1", 8720, time.time(), status)
    job = db_a.create_job("scene.blend", "Scene", 1, 2)
    db_a.update_job(job["id"], owner_id="a")
    with signed_client(app_a) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        assert net_b.sync_with(db_b.peers()[0]) > 0
    assert db_b.get_job(job["id"])["owner_id"] == "a"
    db_a.update_job(job["id"], scene="Updated scene")
    with signed_client(app_b) as client:
        monkeypatch.setattr(httpx, "post", client.post)
        net_a.transport._post_event(db_a.peers()[0], replication.job_event(db_a.get_job(job["id"])))
    assert db_b.get_job(job["id"])["scene"] == "Updated scene"
    for db, net in ((db_a, net_a), (db_b, net_b)):
        net.transport._pool.shutdown()
        db.conn.close()

@pytest.mark.parametrize("status", ["PENDING", "RENDERING", "DONE"])
def test_delivery_render_timestamps_respect_reset_and_producer(secret, tmp_path, status):
    from rman.net.delivery import owner_receive_frame
    db = Database(tmp_path / "metadata.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path, node_id="owner", resolve_blender=lambda b: "blender")
    job = db.create_job("scene.blend", "Scene", 1, 1, output_override=str(tmp_path / "frames") + "/")
    db.update_job(job["id"], owner_id="owner")
    db.update_frame(job["id"], 1, status=status, generation=1, node_id="worker" if status != "PENDING" else None,
                    started_at=100, finished_at=200)
    data = b"new-generation"
    result = owner_receive_frame(qm, job["id"], 1, hashlib.sha256(data).hexdigest(), "worker", data,
                                 generation=1, render_started_at=300, render_finished_at=400)
    assert result["ok"]
    frame = db.get_frame(job["id"], 1)
    assert frame["started_at"] == 300 and frame["finished_at"] == 400
    db.conn.close()

@pytest.mark.parametrize("status,expected_start,expected_finish", [("PENDING", None, None), ("RENDERING", 100, None), ("DONE", 100, 200)])
def test_delivery_without_metadata_falls_back_only_to_proven_times(secret, tmp_path, status, expected_start, expected_finish):
    from rman.net.delivery import owner_receive_frame
    db = Database(tmp_path / "metadata-fallback.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path, node_id="owner", resolve_blender=lambda b: "blender")
    job = db.create_job("scene.blend", "Scene", 1, 1, output_override=str(tmp_path / "frames") + "/")
    db.update_job(job["id"], owner_id="owner")
    db.update_frame(job["id"], 1, status=status, generation=1, node_id="worker" if status != "PENDING" else None,
                    started_at=100, finished_at=200)
    data = b"new-generation"
    assert owner_receive_frame(qm, job["id"], 1, hashlib.sha256(data).hexdigest(), "worker", data,
                               generation=1, render_started_at=float("nan"), render_finished_at=float("inf"))["ok"]
    frame = db.get_frame(job["id"], 1)
    assert frame["started_at"] == expected_start and frame["finished_at"] == expected_finish
    db.conn.close()

def test_unprotected_node_cannot_claim_compatibility_with_protected_peer(secret):
    payload = sign_announcement({"proto": PROTOCOL, "node_id": "peer"}, secret)
    config.save_settings({"farm_secret": ""})
    peer = announce(payload)[0]
    assert peer["compatible"] is False and peer["authenticated"] is False
