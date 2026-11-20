import ipaddress
import json
import socket
import threading

import psutil

from ..applog import log
from .identity import PROTOCOL
from .security import (farm_secret, sign_announcement, verify_announcement, ReplayCache, peer_auth_tag)


def broadcast_targets(udp_port: int) -> list[tuple[str, int]]:
    """Адреса для рассылки анонса. Одного 255.255.255.255 недостаточно: на
    мультихоумной машине (VPN/ZeroTier/Hyper-V) лимит-броадкаст уходит только
    в интерфейс маршрута по умолчанию — если это VPN, анонс НЕ попадает в LAN,
    и партнёры по локалке нас не видят. Поэтому шлём на subnet-directed
    broadcast КАЖДОГО реального IPv4-интерфейса (напр. 192.168.1.255), чтобы
    пакет ушёл и в LAN, плюс 255.255.255.255 как фолбэк для простого случая."""
    targets: list[tuple[str, int]] = []
    try:
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family != socket.AF_INET or not a.address or not a.netmask:
                    continue
                if a.address.startswith(("127.", "169.254.")):  # loopback/link-local
                    continue
                try:
                    net = ipaddress.IPv4Network(f"{a.address}/{a.netmask}", strict=False)
                except ValueError:
                    continue
                targets.append((str(net.broadcast_address), udp_port))
    except Exception:
        pass
    targets.append(("<broadcast>", udp_port))
    seen: set[tuple[str, int]] = set()
    return [t for t in targets if not (t in seen or seen.add(t))]


class Discovery:
    def __init__(self, node_id, udp_port, make_payload, on_announce,
                 interval=2.0, targets=None, online=lambda: True):
        # targets: list[tuple[str, int]] | None — explicit (host, port)
        # destinations; None => broadcast to ("<broadcast>", udp_port).
        self.node_id = node_id
        self.udp_port = udp_port
        self.make_payload = make_payload
        self.on_announce = on_announce
        self.interval = interval
        self.targets = targets
        # Stage 2D: офлайн-режим — не анонсируем себя и игнорируем чужие анонсы
        self.online = online
        self._stop = threading.Event()
        self._rx = None
        self._replay = ReplayCache()

    def start(self) -> None:
        self._rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._rx.bind(("", self.udp_port))
        self._rx.settimeout(0.5)
        threading.Thread(target=self._listen_loop, daemon=True).start()
        threading.Thread(target=self._announce_loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self._rx:
            try:
                self._rx.close()
            except OSError:
                pass

    def _send_announce(self, tx) -> None:
        # Stage 2D: офлайн — не анонсируем себя в сеть
        if not self.online():
            return
        payload = dict(self.make_payload())
        payload["proto"] = PROTOCOL
        payload["node_id"] = self.node_id
        payload = sign_announcement(payload, farm_secret())
        data = json.dumps(payload).encode("utf-8")
        # пересчитываем цели каждый раз: VPN/LAN могут подключаться и
        # отключаться на ходу, состав интерфейсов меняется
        targets = self.targets or broadcast_targets(self.udp_port)
        for t in targets:
            try:
                tx.sendto(data, t)
            except OSError:
                pass

    def _announce_loop(self) -> None:
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

        # первый анонс сразу при старте — иначе новый узел молчит целый
        # interval, и партнёр видит его с задержкой без причины
        self._send_announce(tx)
        while not self._stop.wait(self.interval):
            self._send_announce(tx)
        tx.close()

    def _listen_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._rx.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                payload = json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(payload, dict) or not isinstance(payload.get("node_id"), str):
                continue
            secret = farm_secret()
            authenticated = verify_announcement(payload, secret, self._replay)
            version_ok = payload.get("protocol_version") == PROTOCOL and payload.get("proto") == PROTOCOL
            payload["authenticated"] = authenticated
            credential_ok = authenticated if secret else not bool(payload.get("auth"))
            payload["compatible"] = version_ok and credential_ok
            payload["auth_tag"] = peer_auth_tag(secret) if authenticated else ""
            payload["compatibility_reason"] = (
                "Несовместимая версия протокола — обновите приложение на этом ПК" if not version_ok else
                "Код фермы не совпадает или подпись анонса не подтверждена" if not credential_ok else "")
            if payload.get("node_id") in (None, self.node_id):
                continue
            if not self.online():
                continue
            try:
                self.on_announce(payload, addr[0])
            except Exception:
                log.warning("обработка анонса от %s упала", addr[0], exc_info=True)
