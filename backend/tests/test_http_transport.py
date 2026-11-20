import pytest
from rman.net.http_transport import HttpTransport, PeerError

PEER = {"address": "10.0.0.5", "api_port": 8720}


class _Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code = status
        self._body = {} if body is None else body
        self.text = text

    def json(self):
        return self._body


def test_set_peer_render_posts_and_returns_state(monkeypatch):
    seen = {}

    def fake_post(url, json=None, timeout=None, auth=None):
        seen.update(url=url, json=json, timeout=timeout)
        return _Resp(200, {"on": True})

    monkeypatch.setattr("rman.net.http_transport.httpx.post", fake_post)
    assert HttpTransport(db=None).set_peer_render(PEER, True) is True
    assert seen["url"] == "http://10.0.0.5:8720/api/net/render"
    assert seen["json"] == {"on": True}
    assert seen["timeout"] == 3.0


def test_set_peer_render_transport_failure_is_status_zero(monkeypatch):
    def boom(*a, **k):
        raise OSError("no route to host")

    monkeypatch.setattr("rman.net.http_transport.httpx.post", boom)
    with pytest.raises(PeerError) as ei:
        HttpTransport(db=None).set_peer_render(PEER, True)
    assert ei.value.status == 0


def test_set_peer_render_propagates_target_error(monkeypatch):
    monkeypatch.setattr(
        "rman.net.http_transport.httpx.post",
        lambda *a, **k: _Resp(403, {"detail": "Узел в локальном режиме"}))
    with pytest.raises(PeerError) as ei:
        HttpTransport(db=None).set_peer_render(PEER, True)
    assert ei.value.status == 403
    assert "локальном" in ei.value.detail


def test_set_peer_render_survives_non_object_error_body(monkeypatch):
    # валидный JSON, но не объект: .get() на нём упал бы AttributeError
    monkeypatch.setattr(
        "rman.net.http_transport.httpx.post",
        lambda *a, **k: _Resp(500, ["oops"], text="server error"))
    with pytest.raises(PeerError) as ei:
        HttpTransport(db=None).set_peer_render(PEER, True)
    assert ei.value.status == 500
    assert ei.value.detail == "server error"


class _NonJsonResp:
    """Ответ с кодом < 400, но нежданным телом (редирект, HTML и т.п.):
    .json() бросает как настоящий httpx на не-JSON-теле."""
    def __init__(self, status=200):
        self.status_code = status
        self.text = "<html>redirect</html>"

    def json(self):
        raise ValueError("not json")


def test_set_peer_render_non_object_success_body_raises_peer_error(monkeypatch):
    # 200 с валидным JSON, но не объектом — не должно долетать до .get()
    # необработанным AttributeError
    monkeypatch.setattr(
        "rman.net.http_transport.httpx.post",
        lambda *a, **k: _Resp(200, ["oops"]))
    with pytest.raises(PeerError) as ei:
        HttpTransport(db=None).set_peer_render(PEER, True)
    assert ei.value.status == 200


def test_set_peer_render_redirect_non_json_body_raises_peer_error(monkeypatch):
    # 302 (httpx не следует редиректам сам) с HTML-телом — не ValueError наружу
    monkeypatch.setattr(
        "rman.net.http_transport.httpx.post",
        lambda *a, **k: _NonJsonResp(302))
    with pytest.raises(PeerError) as ei:
        HttpTransport(db=None).set_peer_render(PEER, True)
    assert ei.value.status == 302


def test_set_peer_render_forwards_off(monkeypatch):
    seen = {}

    def fake_post(url, json=None, timeout=None, auth=None):
        seen.update(json=json)
        return _Resp(200, {"on": False})

    monkeypatch.setattr("rman.net.http_transport.httpx.post", fake_post)
    assert HttpTransport(db=None).set_peer_render(PEER, False) is False
    assert seen["json"] == {"on": False}
