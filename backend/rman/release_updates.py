"""Публичные GitHub Releases: проверка в простое, установка только по запросу."""
import hashlib
import random
import re
import tempfile
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

import httpx

from . import config, updater

REPOSITORY = "olegsubdiv/octorender"
RELEASES_URL = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=100"
ASSET_NAME = "OctoRender.exe"
CHECK_INTERVAL = 6 * 60 * 60
ERROR_INTERVAL = 15 * 60
MANUAL_INTERVAL = 60
MAX_BYTES = 256 * 1024 * 1024
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)(?:[.-]?(\d+))?)?", re.I)
_CDN_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}


def version_key(value: str) -> tuple | None:
    match = _VERSION.fullmatch(value)
    if not match:
        return None
    major, minor, patch, pre, serial = match.groups()
    return (int(major), int(minor), int(patch),
            {"alpha": 0, "beta": 1, "rc": 2, None: 3}[pre.lower() if pre else None], int(serial or 0))


def select_release(releases: list, current: str, prereleases: bool) -> dict | None:
    current_key = version_key(current)
    if current_key is None:
        raise updater.UpdateError("Не удалось определить установленную версию")
    candidates = []
    for release in releases:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = release.get("tag_name", "")
        key = version_key(tag) if isinstance(tag, str) else None
        if key and key > current_key and (prereleases or (not release.get("prerelease") and key[3] == 3)):
            candidates.append((key, release))
    if not candidates:
        return None
    _, release = max(candidates, key=lambda item: item[0])
    tag = release["tag_name"]
    raw_assets = release.get("assets")
    if not isinstance(raw_assets, list):
        raise updater.UpdateError("GitHub вернул некорректный список файлов релиза")
    assets = [a for a in raw_assets if isinstance(a, dict)
              and a.get("name") == ASSET_NAME and a.get("state") == "uploaded"]
    if len(assets) != 1:
        raise updater.UpdateError("В новом релизе нет готового OctoRender.exe")
    asset = assets[0]
    digest = asset.get("digest", "")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
        raise updater.UpdateError("У сборки нет контрольной суммы SHA256 от GitHub")
    size = asset.get("size")
    if type(size) is not int or not 1024 * 1024 <= size <= MAX_BYTES:
        raise updater.UpdateError("Некорректный размер сборки обновления")
    url = f"https://github.com/{REPOSITORY}/releases/download/{quote(tag, safe='')}/{ASSET_NAME}"
    if asset.get("browser_download_url") != url:
        raise updater.UpdateError("Сборка находится вне официального репозитория")
    return {"version": tag[1:] if tag[:1].lower() == "v" else tag, "url": url, "sha256": digest[7:].lower(), "size": size,
            "prerelease": bool(release.get("prerelease")) or version_key(tag)[3] < 3,
            "release_url": f"https://github.com/{REPOSITORY}/releases/tag/{quote(tag, safe='')}",
            "published_at": release.get("published_at"), "notes": str(release.get("body") or "")[:6000]}


def _allowed_download_url(url: str) -> bool:
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in _CDN_HOSTS and not parsed.username
            and not parsed.password and parsed.port in (None, 443))


class ReleaseUpdates:
    def __init__(self, *, idle, supported, emit, current=config.APP_VERSION,
                 settings=config.load_settings, client_factory=httpx.Client, clock=time.time,
                 startup_delay=None):
        self.idle, self.supported, self.emit = idle, supported, emit
        self.current, self.settings, self.client_factory, self.clock = current, settings, client_factory, clock
        self._lock = threading.RLock()
        self._operation = threading.Lock()
        self._candidate = None
        self._state = {"status": "idle", "checked_at": None, "error": None}
        self._last_attempt = float("-inf")
        self._next_auto = clock() + (random.uniform(60, 120) if startup_delay is None else startup_delay)

    def _candidate_for_channel(self):
        candidate = self._candidate
        return candidate if candidate and (self.settings().get("update_prereleases", "-" in self.current)
                                           or not candidate["prerelease"]) else None

    def snapshot(self) -> dict:
        with self._lock:
            candidate = self._candidate_for_channel()
            state = dict(self._state)
            if not candidate and state["status"] == "available":
                state["status"] = "idle"
            return {**state, "current_version": self.current, "install_supported": self.supported(),
                    "release": {k: candidate[k] for k in ("version", "release_url", "published_at", "notes")}
                    if candidate else None}

    def _publish(self, **fields):
        with self._lock:
            self._state.update(fields)
        self.emit(self.snapshot())

    def automatic_due(self) -> bool:
        return (self.supported() and self.settings().get("auto_check_updates", True) is True
                and self.clock() >= self._next_auto and self.idle())

    def check(self) -> dict:
        if not self._operation.acquire(blocking=False):
            return self.snapshot()
        try:
            now = self.clock()
            if now - self._last_attempt < MANUAL_INTERVAL:
                return self.snapshot()
            self._last_attempt = now
            self._publish(status="checking", error=None)
            self._next_auto = now + ERROR_INTERVAL
            try:
                with self.client_factory(timeout=15, follow_redirects=False,
                                         headers={"Accept": "application/vnd.github+json",
                                                  "X-GitHub-Api-Version": "2022-11-28",
                                                  "User-Agent": f"OctoRender/{self.current}"}) as client:
                    response = client.get(RELEASES_URL)
                    if response.status_code in (403, 429):
                        retry = response.headers.get("X-RateLimit-Reset", "")
                        after = response.headers.get("Retry-After", "")
                        self._next_auto = max(self._next_auto, float(retry) if retry.isdigit() else 0,
                                              now + int(after) if after.isdigit() else 0)
                    response.raise_for_status()
                    releases = response.json()
                if not isinstance(releases, list):
                    raise updater.UpdateError("GitHub вернул некорректный список релизов")
                candidate = select_release(releases, self.current,
                                           bool(self.settings().get("update_prereleases", "-" in self.current)))
                with self._lock:
                    self._candidate = candidate
                self._next_auto = self.clock() + CHECK_INTERVAL
                self._publish(status="available" if candidate else "up_to_date", checked_at=self.clock(), error=None)
            except (httpx.HTTPError, OSError, ValueError, updater.UpdateError) as exc:
                error = str(exc) if isinstance(exc, updater.UpdateError) else "Не удалось проверить GitHub. Проверьте подключение к интернету"
                self._publish(status="error", error=error)
            return self.snapshot()
        finally:
            self._operation.release()

    def download(self) -> tuple[bytes, str, str]:
        if not self._operation.acquire(blocking=False):
            raise updater.UpdateError("Проверка или загрузка обновления уже выполняется")
        try:
            with self._lock:
                candidate = self._candidate_for_channel()
            if not candidate:
                raise updater.UpdateError("Сначала проверьте наличие обновлений")
            if not self.supported():
                raise updater.UpdateError("Для установки обновления запустите exe-версию приложения")
            if not self.idle():
                raise updater.UpdateError("Есть активные задачи — дождитесь завершения рендера и анализа")
            self._publish(status="downloading", error=None)
            url = candidate["url"]
            deadline = time.monotonic() + 300
            # Временный файл закрывается при любой ошибке, текущий exe здесь не трогаем.
            with tempfile.TemporaryFile() as target, self.client_factory(timeout=30, follow_redirects=False) as client:
                for redirect in range(5):
                    if not _allowed_download_url(url):
                        raise updater.UpdateError("Недопустимый адрес загрузки обновления")
                    with client.stream("GET", url) as response:
                        if response.is_redirect:
                            url = urljoin(url, response.headers.get("Location", ""))
                            continue
                        response.raise_for_status()
                        digest = hashlib.sha256()
                        size = 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > candidate["size"] or time.monotonic() > deadline:
                                raise updater.UpdateError("Превышен размер или время загрузки обновления")
                            target.write(chunk)
                            digest.update(chunk)
                        if size != candidate["size"] or digest.hexdigest() != candidate["sha256"]:
                            raise updater.UpdateError("Сборка повреждена: размер или SHA256 не совпадает")
                        target.seek(0)
                        payload = target.read()
                        if payload[:2] != b"MZ":
                            raise updater.UpdateError("Загруженный файл не является exe")
                        return payload, candidate["sha256"], candidate["version"]
                raise updater.UpdateError("Слишком много перенаправлений при загрузке")
        except (httpx.HTTPError, OSError, ValueError, updater.UpdateError) as exc:
            error = str(exc) if isinstance(exc, updater.UpdateError) else "Не удалось загрузить обновление. Текущая версия сохранена"
            self._publish(status="error", error=error)
            raise updater.UpdateError(error) from exc
        finally:
            self._operation.release()

    def installation_failed(self, error: str):
        self._publish(status="error", error=error)

    def restarting(self):
        self._publish(status="restarting", error=None)
