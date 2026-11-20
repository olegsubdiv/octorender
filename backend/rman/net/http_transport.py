import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..applog import log
from .security import compatible_peers, peer_compatible, FarmAuth


class PeerError(Exception):
    """Отказ адресной команды соседнему узлу.

    status — код ответа приёмника; 0 означает, что ответа не было вовсе
    (таймаут, узел недоступен). Разделение нужно вызывающему: осмысленный
    4xx приёмника надо показать пользователю как есть, транспортный сбой — как
    «узел недоступен».
    """

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class HttpTransport:
    """HTTP-транспорт между узлами: рассылка событий и снапшоты по REST."""

    def __init__(self, db, timeout=3.0):
        self.db = db
        self.timeout = timeout
        self._pool = ThreadPoolExecutor(4)

    def _current_peer(self, peer):
        if self.db is None:
            return peer
        return next((p for p in self.db.peers()
                     if p["node_id"] == peer.get("node_id") and peer_compatible(p)
                     and p["last_seen"] > time.time() - 10), None)

    def broadcast(self, event: dict) -> None:
        peers = [p for p in compatible_peers(self.db.peers()) if p["last_seen"] > time.time() - 10]
        for peer in peers:
            self._pool.submit(self._post_event, peer, event)

    def _post_event(self, peer: dict, event: dict) -> None:
        peer = self._current_peer(peer)
        if peer is None:
            return
        url = f"http://{peer['address']}:{peer['api_port']}/api/net/event"
        try:
            httpx.post(url, json=event, timeout=self.timeout,
                       auth=FarmAuth())
        except Exception:
            log.warning("событие не доставлено пиру %s", url, exc_info=True)

    def fetch_snapshot(self, peer: dict) -> dict | None:
        peer = self._current_peer(peer)
        if peer is None or not peer_compatible(peer):
            return None
        url = f"http://{peer['address']}:{peer['api_port']}/api/net/snapshot"
        try:
            r = httpx.get(url, timeout=self.timeout, auth=FarmAuth())
            r.raise_for_status()
            return r.json()
        except Exception:
            return None

    def set_peer_render(self, peer: dict, on: bool) -> bool:
        """Адресная команда «рендерить/не рендерить» соседнему узлу.

        В отличие от broadcast — не репликация: render_on остаётся локальным
        состоянием каждого узла, здесь мы просто дёргаем чужой тумблер.
        """
        peer = self._current_peer(peer)
        if peer is None:
            raise PeerError(409, "Узел несовместим или код фермы не совпадает")
        url = f"http://{peer['address']}:{peer['api_port']}/api/net/render"
        try:
            r = httpx.post(url, json={"on": on}, timeout=self.timeout,
                           auth=FarmAuth())
        except Exception as e:
            raise PeerError(0, f"Узел недоступен: {e}") from e
        if r.status_code >= 400:
            # тело ошибки может быть не-JSON (HTML от прокси, пусто) ИЛИ валидным
            # JSON, но не объектом (null/строка/список) — .get() тогда упал бы,
            # превратив чистую удалённую ошибку в необработанное исключение
            try:
                body = r.json()
            except ValueError:
                body = None
            detail = (body.get("detail") if isinstance(body, dict) else None) or r.text
            raise PeerError(r.status_code, str(detail))
        try:
            body = r.json()
        except ValueError as e:
            # не-JSON при не-ошибочном коде: редирект, HTML от прокси и т.п.
            raise PeerError(r.status_code, "Неожиданный ответ узла") from e
        if not isinstance(body, dict):
            raise PeerError(r.status_code, "Неожиданный ответ узла")
        return bool(body.get("on"))
