import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Iterable

import httpx

from ..applog import log
from .security import FarmAuth

_CHUNK_SIZE = 1024 * 1024  # 1 MB
CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB — размер чанка при раздаче/скачивании по сети


class FileCache:
    """Content-addressed кэш файлов на диске: имя файла = его sha256.

    Индекс (размер, время последнего использования) хранится в БД
    (таблица cache_index), сами файлы — в `root`. Ограничен `limit_bytes`;
    при превышении вытесняются наименее недавно использованные записи (LRU).
    """

    def __init__(self, db, root: Path, limit_bytes: int):
        self.db = db
        self.root = Path(root)
        self.limit_bytes = limit_bytes
        self.root.mkdir(parents=True, exist_ok=True)
        self._sweep_stale_temp_files()

    def _sweep_stale_temp_files(self) -> None:
        # E: temp-файлы ingest (".tmp-*") и докачки (".dl-*"), пережившие
        # процесс (краш, kill -9), никто больше не докачает/довершит —
        # чистим только те, что старше суток, чтобы не тронуть активную
        # прямо сейчас докачку в соседнем процессе
        now = time.time()
        for pattern in (".tmp-*", ".dl-*"):
            for p in self.root.glob(pattern):
                try:
                    if now - p.stat().st_mtime > 86400:
                        p.unlink()
                except OSError:
                    continue

    def path_of(self, sha256: str) -> Path:
        return self.root / sha256

    def has(self, sha256: str) -> bool:
        entries = {e["sha256"] for e in self.db.cache_entries()}
        if sha256 not in entries:
            return False
        if not self.path_of(sha256).exists():
            return False
        self.db.cache_touch(sha256, time.time())
        return True

    def ingest(self, src: Path) -> str:
        # #5: быстрый путь — src часто уже сидит в кэше под тем же хэшем
        # (повторный анализ той же задачи, повторная упаковка Blender и
        # т.п.); в этом случае копировать его заново (полный проход записи
        # на диск + tmp-файл) незачем — считаем хэш, и если он уже есть,
        # только трогаем last_used и выходим. TOCTOU-инвариант ниже не
        # страдает: если между этим хэшированием и моментом чтения src
        # действительно изменился, следующий вызов ingest() того же src
        # (с новым содержимым) просто не найдёт совпадения и пойдёт
        # медленным путём — никогда не кладём в кэш чужие байты под этим
        # хэшем.
        src = Path(src)
        quick_hash = self._hash_file(src)
        if self.has(quick_hash):
            return quick_hash

        # TOCTOU (#2): hash-then-copy в два прохода допускал, что src
        # изменится между ними — кэш хранил бы новые байты под старым
        # хэшем, и проверка хэша на скачивании ломалась бы навсегда для
        # всех будущих раздач. Поэтому один проход: копируем и хэшируем
        # один и тот же поток байт одновременно — то, что легло в кэш,
        # и есть то, что было захэшировано, by construction.
        tmp = self.root / f".tmp-{uuid.uuid4().hex}"
        hasher = hashlib.sha256()
        try:
            with open(src, "rb") as fsrc, open(tmp, "wb") as fdst:
                while True:
                    chunk = fsrc.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    fdst.write(chunk)
            sha256 = hasher.hexdigest()
            if self.has(sha256):
                # has() already touched the entry
                tmp.unlink(missing_ok=True)
                return sha256
            dest = self.path_of(sha256)
            os.replace(tmp, dest)
        except BaseException:
            # #5: копирование прервалось на середине (диск отвалился, src
            # стал недоступен и т.п.) — не оставляем tmp-мусор в корне
            # кэша; ошибка пробрасывается наверх как есть (ingest либо
            # кладёт файл в кэш целиком, либо не меняет состояние кэша)
            tmp.unlink(missing_ok=True)
            raise
        size = dest.stat().st_size
        self.db.cache_upsert(sha256, size, time.time())
        self._evict()
        return sha256

    def put_stream(self, sha256: str, chunks: Iterable[bytes]) -> bool:
        tmp = self.root / f".tmp-{uuid.uuid4().hex}"
        hasher = hashlib.sha256()
        size = 0
        try:
            with open(tmp, "wb") as f:
                for chunk in chunks:
                    hasher.update(chunk)
                    f.write(chunk)
                    size += len(chunk)
            if hasher.hexdigest() != sha256:
                tmp.unlink(missing_ok=True)
                return False
            dest = self.path_of(sha256)
            os.replace(tmp, dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        self.db.cache_upsert(sha256, size, time.time())
        self._evict()
        return True

    def materialize(self, sha256: str, dest: Path) -> None:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        src = self.path_of(sha256)
        try:
            os.link(src, dest)
        except OSError:
            shutil.copyfile(src, dest)

    def _evict(self) -> None:
        entries = self.db.cache_entries()  # ORDER BY last_used ASC (oldest first)
        total = sum(e["size"] for e in entries)
        i = 0
        while total > self.limit_bytes and i < len(entries) - 1:
            # никогда не трогаем последнюю (самую недавно использованную) запись
            e = entries[i]
            i += 1
            try:
                # #4: жертва может быть занята (раздаётся другому пиру прямо
                # сейчас) — unlink кидает PermissionError. Пропускаем эту
                # запись и переходим к следующей, вместо того чтобы уронить
                # ingest/put_stream; лимит может остаться превышен — не страшно
                self.path_of(e["sha256"]).unlink(missing_ok=True)
                self.db.cache_delete(e["sha256"])
            except OSError:
                log.warning("не удалось вытеснить из кэша %s", e["sha256"],
                            exc_info=True)
                continue
            total -= e["size"]

    @staticmethod
    def _hash_file(path: Path) -> str:
        hasher = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(_CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()


def download_file(cache: FileCache, peer: dict, sha256: str, http=None) -> bool:
    """Качает файл с пира чанками (с докачкой) и кладёт его в `cache`.

    Прогресс пишется во временный файл `.dl-{sha256}` в корне кэша — при
    повторном вызове (после обрыва) докачка продолжается с его размера.
    Любое исключение (сеть, диск) оставляет temp-файл на диске и возвращает
    False, чтобы следующий вызов мог докачать оттуда же.

    `http` — тестовый шим (объект с `.get(url, timeout=...)`); используется
    как есть, без пула соединений. По умолчанию (`http=None`) заводится
    один `httpx.Client` на всё скачивание (#3) — раньше каждый чанк уходил
    отдельным `httpx.get(...)`, заново поднимая соединение на каждый чанк.
    """
    if http is not None:
        return _download_chunks(cache, peer, sha256, http)
    with httpx.Client(timeout=30, auth=FarmAuth()) as client:
        return _download_chunks(cache, peer, sha256, client)


def _download_chunks(cache: FileCache, peer: dict, sha256: str, http) -> bool:
    base = f"http://{peer['address']}:{peer['api_port']}"
    tmp = cache.root / f".dl-{sha256}"
    try:
        offset = tmp.stat().st_size if tmp.exists() else 0
        with open(tmp, "ab") as f:
            while True:
                resp = http.get(f"{base}/api/net/file/{sha256}?offset={offset}",
                                timeout=30)
                if resp.status_code != 200:
                    return False
                chunk = resp.content
                if chunk:
                    f.write(chunk)
                    offset += len(chunk)
                total = resp.headers.get("X-Total-Size")
                chunk_hdr = resp.headers.get("X-Chunk-Size")
                if chunk_hdr == "0" or (total is not None and offset >= int(total)):
                    break

        def _chunks():
            with open(tmp, "rb") as fh:
                while True:
                    block = fh.read(_CHUNK_SIZE)
                    if not block:
                        break
                    yield block

        ok = cache.put_stream(sha256, _chunks())
    except Exception:
        return False

    tmp.unlink(missing_ok=True)
    return ok


def _default_have(peer: dict, sha256: str) -> bool:
    try:
        base = f"http://{peer['address']}:{peer['api_port']}"
        url = f"{base}/api/net/have/{sha256}"
        resp = httpx.get(url, timeout=5, auth=FarmAuth())
        return bool(resp.json().get("have"))
    except Exception:
        return False


def _peer_status(peer: dict) -> str:
    # #6: "занятость" пира берём из его последнего анонса (status_json);
    # отсутствующее/непарсимое поле или незнакомое значение — не повод
    # ставить пира в конец очереди, лечим как обычный ("ready") пир
    try:
        status = json.loads(peer.get("status_json") or "{}").get("status")
    except (ValueError, TypeError, AttributeError):
        return "ready"
    return status or "ready"


def _peer_rank(peer: dict, owner_id: str | None) -> int:
    if owner_id is not None and peer.get("node_id") == owner_id:
        return 0
    return 2 if _peer_status(peer) == "rendering" else 1


def ensure_files(cache: FileCache, manifest: list[dict], peers: list[dict],
                 owner_id: str | None = None,
                 have=None, download=None) -> tuple[bool, str | None]:
    """Все файлы манифеста оказываются в кэше.

    `peers` опрашиваются в порядке: владелец задачи (`node_id == owner_id`)
    первым (если присутствует в списке), затем остальные пиры со статусом
    не "rendering" (из `status_json`; отсутствующий/непарсимый статус
    считается "ready"), и в конце — пиры, которые прямо сейчас рендерят
    (#6). Внутри каждой группы исходный относительный порядок сохраняется.
    `have(peer, sha256) -> bool` по умолчанию — HTTP GET /api/net/have/{sha}.
    `download(cache, peer, sha256) -> bool` по умолчанию — `download_file`.
    Уже закэшированные хэши пропускаются без единого обращения к peers.
    Повторяющиеся sha256 в манифесте скачиваются один раз.
    Отказ отдельного пира (в т.ч. исключение из `have`/`download` — сеть
    легла, пир упал посреди ответа) не обрывает обход — просто пробуем
    следующего.
    """
    if have is None:
        have = _default_have
    if download is None:
        download = download_file

    ordered_peers = sorted(peers, key=lambda p: _peer_rank(p, owner_id))

    seen: set[str] = set()
    for entry in manifest:
        sha256 = entry["sha256"]
        if sha256 in seen:
            continue
        seen.add(sha256)
        if cache.has(sha256):
            continue

        found = False
        for peer in ordered_peers:
            try:
                if have(peer, sha256) and download(cache, peer, sha256):
                    found = True
                    break
            except Exception:
                continue
        if not found:
            return False, f"Файл {entry['relpath']} не найден ни у одного узла"

    return True, None


def materialize_job(cache: FileCache, manifest: list[dict], work_dir: Path) -> None:
    """Раскладывает файлы манифеста по relpath под `work_dir` (hardlink/копия
    через `cache.materialize`) и создаёт `work_dir/'out'`.

    Defense-in-depth: relpath, выходящий за пределы `work_dir` (например,
    из-за ".."), приводит к `ValueError` — ничего не записывается за
    пределами work_dir (manifest уже защищён от traversal при сборке, но
    здесь проверяем ещё раз).

    #2: валидация двухпроходная — сперва все relpath манифеста, потом
    материализация. Иначе манифест [ok, ok, evil] успевал бы записать оба
    "ok"-файла в work_dir до того, как обнаруживался evil-путь и падал
    ValueError — частично материализованная задача-полуфабрикат хуже, чем
    явный отказ до какой-либо записи.
    """
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    work_dir_resolved = work_dir.resolve()

    dests = []
    for entry in manifest:
        relpath = entry["relpath"]
        dest = (work_dir / relpath).resolve()
        if not dest.is_relative_to(work_dir_resolved):
            raise ValueError(f"Путь выходит за пределы рабочей папки: {relpath}")
        dests.append(dest)

    for entry, dest in zip(manifest, dests):
        cache.materialize(entry["sha256"], dest)

    (work_dir / "out").mkdir(parents=True, exist_ok=True)
