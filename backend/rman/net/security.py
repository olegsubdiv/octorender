"""Подпись запросов фермы и изоляция локального интерфейса от LAN."""
import hashlib
import hmac
import ipaddress
import json
import math
import secrets
import tempfile
import threading
import time
from urllib.parse import urlsplit
import httpx
from starlette.responses import JSONResponse
from .. import config
from .identity import PROTOCOL

WINDOW_S = 120
PROTOCOL_HEADER = "X-Octo-Protocol"

def farm_secret():
    value = config.load_settings().get("farm_secret", "")
    return value if isinstance(value, str) else ""

def _mac(secret, message):
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()

def _message(method, target, digest, timestamp, nonce, protocol):
    return "\n".join((str(protocol), method.upper(), target, digest, timestamp, nonce)).encode()

def signed_headers(method, url, body=b"", secret=None, *, timestamp=None, nonce=None):
    headers = {PROTOCOL_HEADER: str(PROTOCOL)}
    secret = farm_secret() if secret is None else secret
    if not secret:
        return headers
    target = httpx.URL(url).raw_path.decode("ascii")
    stamp = str(time.time() if timestamp is None else timestamp)
    nonce = nonce or secrets.token_hex(16)
    digest = hashlib.sha256(body).hexdigest()
    headers["X-Octo-Content-SHA256"] = digest
    signature = _mac(secret, _message(method, target, digest, stamp, nonce, PROTOCOL))
    headers.update({"X-Octo-Time": stamp, "X-Octo-Nonce": nonce, "X-Octo-Signature": signature})
    return headers

def _response_mac(secret, nonce, status, digest, headers):
    message = "\n".join(("RESPONSE", str(PROTOCOL), nonce, str(status), digest,
                          headers.get("x-total-size", ""), headers.get("x-chunk-size", "")))
    return _mac(secret, message.encode())

class FarmAuth(httpx.Auth):
    requires_request_body = True
    requires_response_body = True
    def auth_flow(self, request):
        secret = farm_secret()
        request.headers.update(signed_headers(request.method, str(request.url), request.content, secret))
        response = yield request
        if secret:
            signature = response.headers.get("x-octo-response-signature", "")
            expected = _response_mac(secret, request.headers["x-octo-nonce"], response.status_code,
                                     hashlib.sha256(response.content).hexdigest(), response.headers)
            if not hmac.compare_digest(signature, expected):
                raise httpx.HTTPError("Подпись ответа узла не подтверждена: проверьте код фермы")

class ReplayCache:
    def __init__(self):
        self._seen = {}
        self._lock = threading.Lock()
    def accept(self, key, stamp, now):
        if not math.isfinite(stamp) or abs(now - stamp) > WINDOW_S:
            return False
        with self._lock:
            self._seen = {k: expiry for k, expiry in self._seen.items() if expiry >= now}
            if key in self._seen or len(self._seen) >= 10000:
                return False
            self._seen[key] = stamp + WINDOW_S
            return True

def verify_signature(headers, method, target, digest, secret, replay):
    stamp = headers.get("x-octo-time", "")
    nonce = headers.get("x-octo-nonce", "")
    sig = headers.get("x-octo-signature", "")
    try:
        numeric_stamp = float(stamp)
    except (ValueError, TypeError):
        return False
    if not (16 <= len(nonce) <= 128) or len(sig) != 64 or any(c not in "0123456789abcdef" for c in sig):
        return False
    expected = _mac(secret, _message(method, target, digest, stamp, nonce, headers.get("x-octo-protocol", "")))
    return hmac.compare_digest(sig, expected) and replay.accept((secret, nonce), numeric_stamp, time.time())

def _loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False

def _local_browser(scope, headers):
    if not _loopback((scope.get("client") or ("", 0))[0]):
        return False
    try:
        host = headers.get("host", "")
        if urlsplit("//" + host).hostname not in ("127.0.0.1", "localhost", "::1"):
            return False
        if headers.get("origin"):
            origin = urlsplit(headers["origin"])
            if origin.scheme not in ("http", "https") or origin.netloc != host:
                return False
    except ValueError:
        return False
    return headers.get("sec-fetch-site") not in ("cross-site", "same-site")

class NetworkGuard:
    def __init__(self, app):
        self.app = app
        self.replay = ReplayCache()
    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        is_net = scope["type"] == "http" and scope["path"].startswith("/api/net/")
        error, code = None, 403
        if not is_net:
            if not _local_browser(scope, headers):
                error = "Локальный интерфейс доступен только на этом ПК"
        elif headers.get("x-octo-protocol") != str(PROTOCOL):
            error, code = "Несовместимая версия протокола фермы. Обновите все ПК", 409
        secret = farm_secret()
        if is_net and secret and not headers.get("x-octo-signature"):
            error, code = "Необходима подпись сетевого запроса", 403
        if is_net and error is None and secret:
            target = scope.get("raw_path", scope["path"].encode()).decode("ascii")
            if scope.get("query_string"):
                target += "?" + scope["query_string"].decode("ascii")
            declared_digest = headers.get("x-octo-content-sha256", "")
            if (len(declared_digest) != 64 or any(c not in "0123456789abcdef" for c in declared_digest)
                    or not verify_signature(headers, scope["method"], target, declared_digest, secret, self.replay)):
                return await JSONResponse({"detail": "Неверная или просроченная подпись"}, status_code=403)(scope, receive, send)
            # Большие blend/exe не копируем в RAM ради проверки подписи.
            with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as body:
                digest = hashlib.sha256()
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    body.write(chunk)
                    digest.update(chunk)
                    if not message.get("more_body", False):
                        break
                if not hmac.compare_digest(digest.hexdigest(), declared_digest):
                    error = "Неверный код фермы, подпись или повтор запроса"
                else:
                    body_size = body.tell()
                    body.seek(0)
                    async def replay_body():
                        chunk = body.read(1024 * 1024)
                        return {"type": "http.request", "body": chunk, "more_body": body.tell() < body_size}
                    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as response_body:
                        response_start = None
                        response_digest = hashlib.sha256()
                        async def capture(message):
                            nonlocal response_start
                            if message["type"] == "http.response.start":
                                response_start = message
                            elif message["type"] == "http.response.body":
                                chunk = message.get("body", b"")
                                response_body.write(chunk)
                                response_digest.update(chunk)
                        await self.app(scope, replay_body, capture)
                        if response_start is None:
                            return
                        response_headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in response_start["headers"]}
                        signature = _response_mac(secret, headers["x-octo-nonce"], response_start["status"],
                                                  response_digest.hexdigest(), response_headers)
                        response_start["headers"].append((b"x-octo-response-signature", signature.encode()))
                        await send(response_start)
                        size = response_body.tell()
                        response_body.seek(0)
                        while True:
                            chunk = response_body.read(1024 * 1024)
                            more = response_body.tell() < size
                            await send({"type": "http.response.body", "body": chunk, "more_body": more})
                            if not more:
                                return
        if error:
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            return await JSONResponse({"detail": error}, status_code=code)(scope, receive, send)
        return await self.app(scope, receive, send)

def install_network_guard(app):
    app.add_middleware(NetworkGuard)

def _announcement_bytes(payload):
    return json.dumps({k: v for k, v in payload.items() if k not in
                       ("auth", "compatible", "compatibility_reason", "authenticated", "auth_tag")},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()

def sign_announcement(payload, secret):
    payload = {**payload, "protocol_version": PROTOCOL, "auth_time": time.time(), "auth_nonce": secrets.token_hex(16)}
    if secret:
        payload["auth"] = _mac(secret, b"UDP\n" + _announcement_bytes(payload))
    return payload

def verify_announcement(payload, secret, replay):
    if not secret:
        return False
    signature = payload.get("auth", "")
    try:
        stamp = float(payload.get("auth_time", 0))
        nonce = payload["auth_nonce"]
        if not isinstance(nonce, str) or not 16 <= len(nonce) <= 128 or not isinstance(signature, str):
            return False
        expected = _mac(secret, b"UDP\n" + _announcement_bytes(payload))
        return hmac.compare_digest(signature, expected) and replay.accept((secret, nonce), stamp, time.time())
    except (TypeError, ValueError, KeyError):
        return False

def peer_auth_tag(secret):
    return _mac(secret, b"OctoRender verified discovery") if secret else ""

def peer_status(peer):
    try:
        status = json.loads(peer.get("status_json") or "{}")
        return status if isinstance(status, dict) else {}
    except (ValueError, TypeError):
        return {}

def peer_compatible(peer):
    status = peer_status(peer)
    if status.get("protocol_version") != PROTOCOL or status.get("compatible") is not True:
        return False
    secret = farm_secret()
    return not secret or hmac.compare_digest(str(status.get("auth_tag", "")), peer_auth_tag(secret))

def compatible_peers(peers):
    return [p for p in peers if peer_compatible(p)]


def peer_for_ui(peer):
    status = peer_status(peer)
    if not peer_compatible(peer):
        status["compatible"] = False
        status["compatibility_reason"] = status.get("compatibility_reason") or (
            "Несовместимая версия протокола — обновите приложение на этом ПК"
            if status.get("protocol_version") != PROTOCOL else
            "Код фермы изменён — дождитесь подтверждённого анонса с тем же кодом")
    status.pop("auth_tag", None)
    return {**peer, "status_json": json.dumps(status, ensure_ascii=False)}


def accept_announcement(existing, payload, now):
    # Неподписанный анонс не может затереть подтверждённую машину
    # и тем самым остановить её рендер или сбросить клеймы.
    return not (farm_secret() and not payload.get("authenticated") and existing
                and peer_compatible(existing))
