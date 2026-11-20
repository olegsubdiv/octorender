import socket
import time
from collections import namedtuple

from rman.net.discovery import Discovery, broadcast_targets

_Addr = namedtuple("_Addr", "family address netmask broadcast ptp")


def test_broadcast_targets_sends_to_each_subnet_not_only_limited_broadcast(monkeypatch):
    # мультихоумная машина: LAN + VPN + link-local + loopback. Анонс должен
    # уйти на subnet-broadcast LAN (иначе партнёр по локалке нас не увидит,
    # если маршрут по умолчанию — через VPN).
    fake = {
        "Ethernet": [_Addr(socket.AF_INET, "192.168.1.101", "255.255.255.0", None, None)],
        "tun0": [_Addr(socket.AF_INET, "10.0.0.1", "255.255.255.252", None, None)],
        "linklocal": [_Addr(socket.AF_INET, "169.254.1.2", "255.255.0.0", None, None)],
        "lo": [_Addr(socket.AF_INET, "127.0.0.1", "255.0.0.0", None, None)],
    }
    monkeypatch.setattr("rman.net.discovery.psutil.net_if_addrs", lambda: fake)
    targets = broadcast_targets(8722)
    assert ("192.168.1.255", 8722) in targets   # LAN subnet-broadcast — главное
    assert ("10.0.0.3", 8722) in targets          # VPN /30 subnet-broadcast (безвредно)
    assert ("<broadcast>", 8722) in targets       # фолбэк сохранён
    assert all(not t[0].startswith("169.254") for t in targets)   # link-local исключён
    assert all(t[0] != "127.255.255.255" for t in targets)        # loopback исключён


def test_two_nodes_discover_each_other_on_loopback():
    seen_a, seen_b = [], []
    a = Discovery("aaa", 18922, lambda: {"name": "PC-A", "api_port": 1},
                  lambda p, ip: seen_a.append((p, ip)),
                  interval=0.1, targets=[("127.0.0.1", 18923)])
    b = Discovery("bbb", 18923, lambda: {"name": "PC-B", "api_port": 2},
                  lambda p, ip: seen_b.append((p, ip)),
                  interval=0.1, targets=[("127.0.0.1", 18922)])
    a.start(); b.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (not seen_a or not seen_b):
            time.sleep(0.05)
    finally:
        a.stop(); b.stop()
    assert any(p["node_id"] == "bbb" and p["name"] == "PC-B" for p, _ in seen_a)
    assert any(p["node_id"] == "aaa" for p, _ in seen_b)
    # свои анонсы не приходят
    assert all(p["node_id"] != "aaa" for p, _ in seen_a)


def test_announce_skipped_when_offline():
    # офлайн — _send_announce не должен слать ничего через сокет
    calls = []
    fake_tx = type("Tx", (), {"sendto": lambda self, *a: calls.append(a)})()
    d = Discovery("aaa", 18930, lambda: {"name": "A", "api_port": 1},
                  lambda p, ip: None, online=lambda: False)
    d._send_announce(fake_tx)
    assert calls == []


def test_announce_sent_when_online():
    # онлайн (дефолт) — _send_announce шлёт хотя бы один пакет
    calls = []
    fake_tx = type("Tx", (), {"sendto": lambda self, *a: calls.append(a)})()
    d = Discovery("aaa", 18931, lambda: {"name": "A", "api_port": 1},
                  lambda p, ip: None, online=lambda: True,
                  targets=[("127.0.0.1", 18932)])
    d._send_announce(fake_tx)
    assert len(calls) >= 1


def test_offline_node_ignores_incoming_announces():
    # узел b офлайн: анонсы от a приходят на сокет, но on_announce не должен
    # вызываться (гейт в _listen_loop)
    seen_a, seen_b = [], []
    a = Discovery("aaa", 18933, lambda: {"name": "PC-A", "api_port": 1},
                  lambda p, ip: seen_a.append((p, ip)),
                  interval=0.1, targets=[("127.0.0.1", 18934)])
    b = Discovery("bbb", 18934, lambda: {"name": "PC-B", "api_port": 2},
                  lambda p, ip: seen_b.append((p, ip)),
                  interval=0.1, targets=[("127.0.0.1", 18933)],
                  online=lambda: False)
    a.start(); b.start()
    try:
        time.sleep(0.5)
    finally:
        a.stop(); b.stop()
    assert seen_b == []  # b офлайн — чужие анонсы игнорирует


def test_wrong_protocol_visible_but_incompatible():
    port = 18924
    seen = []
    a = Discovery("aaa", port, lambda: {"name": "A", "api_port": 1},
                  lambda p, ip: seen.append(p), interval=0.1,
                  targets=[("127.0.0.1", port)])
    a.start()
    try:
        import json
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.sendto(json.dumps({"proto": 99, "node_id": "bad"}).encode(),
                 ("127.0.0.1", port))
        s.close()
        time.sleep(0.4)
    finally:
        a.stop()
    bad = next(p for p in seen if p["node_id"] == "bad")
    assert bad["compatible"] is False
    assert bad["compatibility_reason"]
