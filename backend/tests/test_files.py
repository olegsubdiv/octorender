import hashlib
import os
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
from fastapi.testclient import TestClient
from rman import api
from rman.db import Database
from rman.net.files import CHUNK_SIZE, FileCache, download_file, ensure_files, materialize_job
from rman.queue_manager import QueueManager


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "test.sqlite3")


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_src(tmp_path, name, data: bytes):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_ingest_twice_keeps_one_file_and_touches(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10_000_000)
    src = make_src(tmp_path, "a.bin", b"hello world" * 100)
    h1 = cache.ingest(src)
    entries_after_first = db.cache_entries()
    assert len(entries_after_first) == 1
    assert entries_after_first[0]["sha256"] == h1

    # second ingest of identical content should not duplicate, but should
    # update last_used (touch)
    time.sleep(0.01)
    h2 = cache.ingest(src)
    assert h1 == h2
    entries_after_second = db.cache_entries()
    assert len(entries_after_second) == 1
    assert entries_after_second[0]["last_used"] > entries_after_first[0]["last_used"]

    cache_files = list((tmp_path / "cache").iterdir())
    assert len(cache_files) == 1


def test_ingest_self_consistent_even_if_src_mutates_after_hash_pass(db, tmp_path, monkeypatch):
    # TOCTOU (#2): старая реализация хэширует src отдельным проходом, потом
    # копирует его отдельным проходом — если src меняется между ними, кэш
    # хранит НОВЫЕ байты под хэшем СТАРЫХ, и self-consistency ломается
    # навсегда для всех будущих загрузчиков. Правильная реализация хэширует
    # тот же поток байт, что копируется (single pass) и никогда не читает src
    # отдельно ради хэша — инвариант ниже держится by construction.
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10_000_000)
    src = make_src(tmp_path, "race.bin", b"original content")

    original_hash_file = FileCache._hash_file

    def racing_hash_file(path):
        h = original_hash_file(path)
        if Path(path) == src:
            # src меняется ПОСЛЕ того, как этот вызов его захэшировал —
            # моделирует TOCTOU-окно старой (buggy) реализации
            src.write_bytes(b"mutated content, different from what was hashed")
        return h

    monkeypatch.setattr(FileCache, "_hash_file", staticmethod(racing_hash_file))

    returned = cache.ingest(src)

    assert FileCache._hash_file(cache.path_of(returned)) == returned


def test_ingest_already_cached_skips_copy_no_tmp_file_created(db, tmp_path):
    # #5: fast path — содержимое уже в кэше под тем же хэшем (повторный
    # анализ той же задачи и т.п.) не должно приводить к полной
    # копии-с-хэшем на диск: ни новый .tmp-* файл в корне кэша, ни
    # перезапись содержимого под уже существующим именем (mtime не
    # меняется), но touch (last_used) всё равно должен произойти
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"already-cached content" * 1000
    src = make_src(tmp_path, "cached.bin", data)
    h1 = cache.ingest(src)

    cache_path = cache.path_of(h1)
    mtime_before = cache_path.stat().st_mtime
    files_before = set(p.name for p in cache.root.iterdir())
    last_used_before = db.cache_entries()[0]["last_used"]

    time.sleep(0.01)
    h2 = cache.ingest(src)

    assert h2 == h1
    assert cache_path.stat().st_mtime == mtime_before  # content never rewritten

    files_after = set(p.name for p in cache.root.iterdir())
    assert files_after == files_before  # no stray .tmp-* left behind

    entries_after = db.cache_entries()
    assert len(entries_after) == 1
    assert entries_after[0]["last_used"] > last_used_before  # touch still happened


def test_ingest_cleans_up_tmp_when_copy_fails_midway(db, tmp_path, monkeypatch):
    # #5: try/except вокруг копирования — ошибка чтения src в процессе
    # копирования (диск отвалился, файл стал недоступен и т.п.) не должна
    # оставлять .tmp-* мусор в корне кэша; исключение по-прежнему
    # пробрасывается наверх (ingest либо кладёт файл в кэш целиком, либо
    # не меняет состояние кэша вовсе)
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"B" * (1024 * 1024 + 10)
    src = make_src(tmp_path, "flaky.bin", data)

    real_open = open
    open_calls = {"n": 0}

    class FlakyReader:
        def __init__(self, fh):
            self._fh = fh

        def read(self, n=-1):
            raise OSError("simulated disk read failure mid-copy")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()
            return False

        def __getattr__(self, name):
            return getattr(self._fh, name)

    def fake_open(path, mode="r", *a, **kw):
        fh = real_open(path, mode, *a, **kw)
        if Path(path) == src and mode == "rb":
            open_calls["n"] += 1
            # 1st open of src is the fast-path pre-check hash (must succeed,
            # content isn't cached yet); 2nd open is the real copy pass —
            # that's the one we want to fail mid-way
            if open_calls["n"] == 2:
                return FlakyReader(fh)
        return fh

    monkeypatch.setattr("rman.net.files.open", fake_open, raising=False)

    with pytest.raises(OSError):
        cache.ingest(src)

    assert list(cache.root.glob(".tmp-*")) == []
    assert db.cache_entries() == []


def test_init_sweeps_stale_temp_files(db, tmp_path):
    # E: временные файлы ингеста/докачки, пережившие процесс (краш, kill -9)
    # и старше 24ч, — мусор, который никто больше не докачает/довершит;
    # свежие (моложе 24ч) — возможно, ещё активная докачка, не трогаем
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    old_tmp = cache_dir / ".tmp-old"
    old_tmp.write_bytes(b"x")
    old_time = time.time() - 90000  # > 24h
    os.utime(old_tmp, (old_time, old_time))

    fresh_dl = cache_dir / ".dl-fresh"
    fresh_dl.write_bytes(b"y")

    FileCache(db, cache_dir, limit_bytes=10 ** 9)

    assert not old_tmp.exists()
    assert fresh_dl.exists()


def test_has_and_path_of(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10_000_000)
    data = b"content for has/path_of test"
    h = sha256_of(data)
    assert cache.has(h) is False
    assert cache.path_of(h) == (tmp_path / "cache" / h)

    src = make_src(tmp_path, "b.bin", data)
    cache.ingest(src)
    assert cache.has(h) is True
    assert cache.path_of(h).exists()
    assert cache.path_of(h).read_bytes() == data


def test_put_stream_correct_hash_returns_true_and_stores_file(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10_000_000)
    data = b"streamed content" * 50
    h = sha256_of(data)

    def chunks():
        yield data[:10]
        yield data[10:]

    ok = cache.put_stream(h, chunks())
    assert ok is True
    assert cache.has(h) is True
    assert cache.path_of(h).read_bytes() == data
    entries = db.cache_entries()
    assert len(entries) == 1
    assert entries[0]["sha256"] == h
    assert entries[0]["size"] == len(data)


def test_put_stream_wrong_hash_returns_false_and_leaves_no_file(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10_000_000)
    data = b"some data that does not match the claimed hash"
    wrong_hash = "0" * 64

    def chunks():
        yield data

    ok = cache.put_stream(wrong_hash, chunks())
    assert ok is False
    assert cache.has(wrong_hash) is False
    assert not cache.path_of(wrong_hash).exists()
    # no temp file litter left behind in cache root
    assert list((tmp_path / "cache").iterdir()) == []
    assert db.cache_entries() == []


def test_materialize_content_and_overwrites_existing_dest(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10_000_000)
    data = b"materialize me" * 20
    src = make_src(tmp_path, "c.bin", data)
    h = cache.ingest(src)

    dest = tmp_path / "out" / "result.bin"
    cache.materialize(h, dest)
    assert dest.exists()
    assert dest.read_bytes() == data

    # materializing again onto an existing dest must replace it, not fail
    cache.materialize(h, dest)
    assert dest.read_bytes() == data


def test_eviction_removes_oldest_from_disk_and_index(db, tmp_path):
    # size each entry so exactly 2 fit under the limit
    data_a = b"A" * 1000
    data_b = b"B" * 1000
    data_c = b"C" * 1000
    limit = 2000  # room for exactly two 1000-byte files

    cache = FileCache(db, tmp_path / "cache", limit_bytes=limit)

    src_a = make_src(tmp_path, "a.bin", data_a)
    src_b = make_src(tmp_path, "b.bin", data_b)
    src_c = make_src(tmp_path, "c.bin", data_c)

    h_a = cache.ingest(src_a)
    time.sleep(0.01)
    h_b = cache.ingest(src_b)
    time.sleep(0.01)
    h_c = cache.ingest(src_c)  # ingest of 3rd should evict the oldest (a)

    assert cache.has(h_a) is False
    assert not cache.path_of(h_a).exists()
    assert cache.has(h_b) is True
    assert cache.has(h_c) is True
    assert cache.path_of(h_b).exists()
    assert cache.path_of(h_c).exists()

    remaining_hashes = {e["sha256"] for e in db.cache_entries()}
    assert remaining_hashes == {h_b, h_c}


def test_evict_skips_permission_error_and_continues(db, tmp_path, monkeypatch):
    # #4: вытесняемый файл может быть занят (раздаётся другому пиру прямо
    # сейчас) — unlink кидает PermissionError. evict не должен падать и
    # обрывать ingest/put_stream, а просто пропустить эту запись и
    # продолжить со следующей (лимит может остаться превышен — не страшно)
    data_a = b"A" * 1000
    data_b = b"B" * 1000
    data_c = b"C" * 1000
    limit = 2000  # room for exactly two entries — a and b both survive until c arrives

    cache = FileCache(db, tmp_path / "cache", limit_bytes=limit)
    src_a = make_src(tmp_path, "a.bin", data_a)
    src_b = make_src(tmp_path, "b.bin", data_b)
    src_c = make_src(tmp_path, "c.bin", data_c)

    h_a = cache.ingest(src_a)
    time.sleep(0.01)
    h_b = cache.ingest(src_b)
    time.sleep(0.01)

    original_unlink = Path.unlink

    def flaky_unlink(self, *a, **kw):
        if self == cache.path_of(h_a):
            raise PermissionError("in use, still being served")
        return original_unlink(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)

    h_c = cache.ingest(src_c)  # triggers eviction; a's unlink fails, b's succeeds

    assert h_c is not None
    assert cache.has(h_a) is True   # unlink failed -> entry untouched
    assert cache.has(h_b) is False  # eviction moved on to the next victim
    assert cache.has(h_c) is True


PEER = {"address": "testserver", "api_port": 0}


class ClientHttpShim:
    """Fake `http` module for download_file: proxies GET requests to a
    TestClient-wrapped FastAPI app, optionally raising after N successful
    calls to simulate a dropped connection."""

    def __init__(self, client: TestClient, fail_at_call: int | None = None):
        self.client = client
        self.fail_at_call = fail_at_call
        self.call_count = 0
        self.offsets: list[int] = []

    def get(self, url, timeout=None):
        self.call_count += 1
        parts = urlsplit(url)
        params = dict(parse_qsl(parts.query))
        self.offsets.append(int(params.get("offset", 0)))
        if self.fail_at_call is not None and self.call_count >= self.fail_at_call:
            raise RuntimeError("simulated network failure")
        return self.client.get(parts.path, params=params)


class _FakeResponse:
    def __init__(self, status_code, content, headers):
        self.status_code = status_code
        self.content = content
        self.headers = headers


class CorruptingHttpShim(ClientHttpShim):
    """Like ClientHttpShim, but flips a byte in the first successful chunk
    it returns, so the resulting download fails hash verification."""

    def __init__(self, client: TestClient):
        super().__init__(client)
        self._corrupted = False

    def get(self, url, timeout=None):
        resp = super().get(url, timeout=timeout)
        if not self._corrupted and resp.content:
            self._corrupted = True
            corrupted = bytearray(resp.content)
            corrupted[0] ^= 0xFF
            return _FakeResponse(resp.status_code, bytes(corrupted), resp.headers)
        return resp


@pytest.fixture
def peer_client(tmp_path):
    peer_dir = tmp_path / "peer"
    peer_dir.mkdir()
    peer_db = Database(peer_dir / "peer.sqlite3")
    peer_qm = QueueManager(peer_db, data_dir=peer_dir,
                           resolve_blender=lambda bid: "C:/fake/blender.exe",
                           probe=lambda p: {}, suggest_blender=lambda v: None)
    app = api.create_app(peer_qm, get_blenders=lambda: [], rescan_blenders=lambda: [])
    app.state.cache = FileCache(peer_db, peer_dir / "cache", limit_bytes=10 ** 9)
    with TestClient(app) as client:
        yield client


def _ingest_bytes(cache: FileCache, tmp_path, name: str, data: bytes) -> str:
    src = tmp_path / name
    src.write_bytes(data)
    return cache.ingest(src)


def test_download_file_full_success(db, tmp_path, peer_client):
    cache = FileCache(db, tmp_path / "local_cache", limit_bytes=10 ** 9)
    data = b"y" * (5 * 1024 * 1024 + 123)  # spans two chunks
    sha256 = _ingest_bytes(peer_client.app.state.cache, tmp_path, "full.bin", data)

    shim = ClientHttpShim(peer_client)
    ok = download_file(cache, PEER, sha256, http=shim)

    assert ok is True
    assert cache.has(sha256) is True
    assert cache.path_of(sha256).read_bytes() == data
    assert not (cache.root / f".dl-{sha256}").exists()


def test_download_file_resumes_after_drop(db, tmp_path, peer_client):
    cache = FileCache(db, tmp_path / "local_cache", limit_bytes=10 ** 9)
    data = b"z" * (6 * 1024 * 1024)  # two chunks: 4 MB + 2 MB
    sha256 = _ingest_bytes(peer_client.app.state.cache, tmp_path, "resume.bin", data)

    flaky = ClientHttpShim(peer_client, fail_at_call=2)
    ok = download_file(cache, PEER, sha256, http=flaky)

    assert ok is False
    tmp = cache.root / f".dl-{sha256}"
    assert tmp.exists()
    assert tmp.read_bytes() == data[:CHUNK_SIZE]

    healthy = ClientHttpShim(peer_client)
    ok2 = download_file(cache, PEER, sha256, http=healthy)

    assert ok2 is True
    assert healthy.offsets[0] == CHUNK_SIZE  # resumed from the partial temp file
    assert cache.path_of(sha256).read_bytes() == data
    assert not tmp.exists()


def test_download_file_corruption_returns_false(db, tmp_path, peer_client):
    cache = FileCache(db, tmp_path / "local_cache", limit_bytes=10 ** 9)
    data = b"w" * 1024
    sha256 = _ingest_bytes(peer_client.app.state.cache, tmp_path, "bad.bin", data)

    shim = CorruptingHttpShim(peer_client)
    ok = download_file(cache, PEER, sha256, http=shim)

    assert ok is False
    assert cache.has(sha256) is False
    assert not (cache.root / f".dl-{sha256}").exists()


def test_download_file_reuses_single_httpx_client_across_chunks(db, tmp_path, monkeypatch):
    # #3: раньше каждый чанк уходил отдельным httpx.get(...), заново
    # поднимая соединение на каждый чанк; теперь на весь download_file (при
    # http=None, реальный путь) должен создаваться ровно один httpx.Client,
    # переиспользуемый на все чанки скачивания
    cache = FileCache(db, tmp_path / "local_cache", limit_bytes=10 ** 9)
    data = b"x" * (2 * CHUNK_SIZE + 100)  # forces 3 chunk fetches
    sha256 = sha256_of(data)

    instantiations = []

    class _FakeResp:
        def __init__(self, status_code, content, headers):
            self.status_code = status_code
            self.content = content
            self.headers = headers

    class FakeClient:
        def __init__(self, timeout=None, auth=None):
            instantiations.append(1)
            self.calls = 0

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, timeout=None):
            self.calls += 1
            parts = urlsplit(url)
            params = dict(parse_qsl(parts.query))
            offset = int(params.get("offset", 0))
            chunk = data[offset:offset + CHUNK_SIZE]
            return _FakeResp(200, chunk, {"X-Total-Size": str(len(data)),
                                          "X-Chunk-Size": str(len(chunk))})

    monkeypatch.setattr("rman.net.files.httpx.Client", FakeClient)

    ok = download_file(cache, PEER, sha256, http=None)

    assert ok is True
    assert len(instantiations) == 1  # exactly one Client for the whole download
    assert cache.path_of(sha256).read_bytes() == data


# --- ensure_files ---------------------------------------------------------


def _manifest_entry(cache: FileCache, tmp_path, name: str, data: bytes) -> dict:
    src = tmp_path / f"src-{name}"
    src.write_bytes(data)
    sha256 = cache.ingest(src)
    return {"relpath": name, "sha256": sha256, "size": len(data)}


def test_ensure_files_all_cached_makes_no_peer_calls(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    entries = [
        _manifest_entry(cache, tmp_path, "a.txt", b"aaa"),
        _manifest_entry(cache, tmp_path, "b.txt", b"bbb"),
    ]

    have_calls = []
    download_calls = []

    def fake_have(peer, sha256):
        have_calls.append((peer, sha256))
        return True

    def fake_download(cache, peer, sha256):
        download_calls.append((peer, sha256))
        return True

    result = ensure_files(cache, entries, peers=[{"node_id": "p1", "address": "x", "api_port": 1}],
                          have=fake_have, download=fake_download)

    assert result == (True, None)
    assert have_calls == []
    assert download_calls == []


def test_ensure_files_downloads_only_missing_from_correct_peer(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    cached = _manifest_entry(cache, tmp_path, "cached.txt", b"cached-data")

    data_b = b"missing-b-data"
    data_c = b"missing-c-data"
    sha_b = hashlib.sha256(data_b).hexdigest()
    sha_c = hashlib.sha256(data_c).hexdigest()
    entry_b = {"relpath": "b.txt", "sha256": sha_b, "size": len(data_b)}
    entry_c = {"relpath": "c.txt", "sha256": sha_c, "size": len(data_c)}

    peer_a = {"node_id": "peerA", "address": "a", "api_port": 1}
    peer_b = {"node_id": "peerB", "address": "b", "api_port": 2}
    remote_data = {sha_b: data_b, sha_c: data_c}

    have_calls = []
    download_calls = []

    def fake_have(peer, sha256):
        have_calls.append((peer["node_id"], sha256))
        if sha256 == sha_b:
            return peer["node_id"] == "peerA"
        if sha256 == sha_c:
            return peer["node_id"] == "peerB"
        return False

    def fake_download(cache, peer, sha256):
        download_calls.append((peer["node_id"], sha256))
        return cache.put_stream(sha256, [remote_data[sha256]])

    result = ensure_files(cache, [cached, entry_b, entry_c], peers=[peer_a, peer_b],
                          have=fake_have, download=fake_download)

    assert result == (True, None)
    assert cache.has(sha_b) is True
    assert cache.has(sha_c) is True
    assert cache.path_of(sha_b).read_bytes() == data_b
    assert cache.path_of(sha_c).read_bytes() == data_c
    assert (peer_a["node_id"], sha_b) in download_calls
    assert (peer_b["node_id"], sha_c) in download_calls
    assert (peer_a["node_id"], sha_c) not in download_calls
    assert (peer_b["node_id"], sha_b) not in download_calls


def test_ensure_files_retries_next_peer_on_download_failure(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"retry-data"
    sha256 = hashlib.sha256(data).hexdigest()
    entry = {"relpath": "retry.txt", "sha256": sha256, "size": len(data)}

    peer_1 = {"node_id": "p1", "address": "a", "api_port": 1}
    peer_2 = {"node_id": "p2", "address": "b", "api_port": 2}

    def fake_have(peer, sha256):
        return True

    attempts = []

    def fake_download(cache, peer, sha256):
        attempts.append(peer["node_id"])
        if peer["node_id"] == "p1":
            return False
        return cache.put_stream(sha256, [data])

    result = ensure_files(cache, [entry], peers=[peer_1, peer_2],
                          have=fake_have, download=fake_download)

    assert result == (True, None)
    assert attempts == ["p1", "p2"]
    assert cache.has(sha256) is True


def test_ensure_files_queries_owner_peer_first(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"owner-data"
    sha256 = hashlib.sha256(data).hexdigest()
    entry = {"relpath": "owned.txt", "sha256": sha256, "size": len(data)}

    owner_peer = {"node_id": "owner", "address": "o", "api_port": 1}
    other_peer = {"node_id": "other", "address": "x", "api_port": 2}
    # owner listed LAST in the peers argument
    peers = [other_peer, owner_peer]

    have_calls = []

    def fake_have(peer, sha256):
        have_calls.append(peer["node_id"])
        return peer["node_id"] == "owner"

    def fake_download(cache, peer, sha256):
        return cache.put_stream(sha256, [data])

    result = ensure_files(cache, [entry], peers=peers, owner_id="owner",
                          have=fake_have, download=fake_download)

    assert result == (True, None)
    assert have_calls[0] == "owner"


def test_ensure_files_nobody_has_returns_false_with_relpath(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"nowhere-data"
    sha256 = hashlib.sha256(data).hexdigest()
    entry = {"relpath": "ghost.blend", "sha256": sha256, "size": len(data)}

    def fake_have(peer, sha256):
        return False

    def fake_download(cache, peer, sha256):
        raise AssertionError("download should not be called when nobody has the file")

    result = ensure_files(cache, [entry], peers=[{"node_id": "p", "address": "a", "api_port": 1}],
                          have=fake_have, download=fake_download)

    ok, msg = result
    assert ok is False
    assert "ghost.blend" in msg


def test_ensure_files_dedups_duplicate_sha_single_download(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"shared-data"
    sha256 = hashlib.sha256(data).hexdigest()
    entry1 = {"relpath": "one.txt", "sha256": sha256, "size": len(data)}
    entry2 = {"relpath": "two.txt", "sha256": sha256, "size": len(data)}

    download_calls = []

    def fake_have(peer, sha256):
        return True

    def fake_download(cache, peer, sha256):
        download_calls.append(sha256)
        return cache.put_stream(sha256, [data])

    result = ensure_files(cache, [entry1, entry2], peers=[{"node_id": "p", "address": "a", "api_port": 1}],
                          have=fake_have, download=fake_download)

    assert result == (True, None)
    assert download_calls == [sha256]


def test_ensure_files_peer_exception_falls_back_to_next_peer(db, tmp_path):
    # #6: have()/download() бросающие исключение (сеть легла посреди
    # запроса и т.п.) должны считаться отказом этого пира, а не обрывать
    # весь ensure_files
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"exc-data"
    sha256 = hashlib.sha256(data).hexdigest()
    entry = {"relpath": "exc.txt", "sha256": sha256, "size": len(data)}

    peer_1 = {"node_id": "p1", "address": "a", "api_port": 1}
    peer_2 = {"node_id": "p2", "address": "b", "api_port": 2}

    def flaky_have(peer, sha256):
        if peer["node_id"] == "p1":
            raise RuntimeError("peer unreachable")
        return True

    def fake_download(cache, peer, sha256):
        return cache.put_stream(sha256, [data])

    result = ensure_files(cache, [entry], peers=[peer_1, peer_2],
                          have=flaky_have, download=fake_download)

    assert result == (True, None)
    assert cache.has(sha256) is True


def test_ensure_files_orders_rendering_peer_after_ready_peer(db, tmp_path):
    # #6: пир с status "rendering" (из status_json) опрашивается после
    # пиров без этого статуса, даже если он стоит первым во входном списке
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"rank-data"
    sha256 = hashlib.sha256(data).hexdigest()
    entry = {"relpath": "rank.txt", "sha256": sha256, "size": len(data)}

    busy_peer = {"node_id": "busy", "address": "b", "api_port": 1,
                "status_json": '{"status": "rendering"}'}
    idle_peer = {"node_id": "idle", "address": "i", "api_port": 2,
                "status_json": '{"status": "ready"}'}
    peers = [busy_peer, idle_peer]  # busy listed first in the input

    have_order = []

    def fake_have(peer, sha256):
        have_order.append(peer["node_id"])
        return True

    def fake_download(cache, peer, sha256):
        return cache.put_stream(sha256, [data])

    result = ensure_files(cache, [entry], peers=peers,
                          have=fake_have, download=fake_download)

    assert result == (True, None)
    assert have_order[0] == "idle"


def test_ensure_files_unknown_status_treated_as_ready_before_rendering(db, tmp_path):
    # #6: пир без status_json (или непарсимым) — считается "ready", не
    # "rendering", и опрашивается раньше явно занятого пира
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"unknown-status-data"
    sha256 = hashlib.sha256(data).hexdigest()
    entry = {"relpath": "unk.txt", "sha256": sha256, "size": len(data)}

    busy_peer = {"node_id": "busy", "address": "b", "api_port": 1,
                "status_json": '{"status": "rendering"}'}
    unknown_peer = {"node_id": "unknown", "address": "u", "api_port": 2}
    peers = [busy_peer, unknown_peer]

    have_order = []

    def fake_have(peer, sha256):
        have_order.append(peer["node_id"])
        return True

    def fake_download(cache, peer, sha256):
        return cache.put_stream(sha256, [data])

    result = ensure_files(cache, [entry], peers=peers,
                          have=fake_have, download=fake_download)

    assert result == (True, None)
    assert have_order[0] == "unknown"


# --- materialize_job -------------------------------------------------------


def test_materialize_job_creates_nested_paths_and_out_dir(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data_a = b"nested-a-content"
    data_b = b"top-b-content"
    src_a = make_src(tmp_path, "src-a.bin", data_a)
    src_b = make_src(tmp_path, "src-b.bin", data_b)
    sha_a = cache.ingest(src_a)
    sha_b = cache.ingest(src_b)
    manifest = [
        {"relpath": "sub/dir/a.txt", "sha256": sha_a, "size": len(data_a)},
        {"relpath": "b.txt", "sha256": sha_b, "size": len(data_b)},
    ]

    work_dir = tmp_path / "job1"
    materialize_job(cache, manifest, work_dir)

    assert (work_dir / "sub" / "dir" / "a.txt").read_bytes() == data_a
    assert (work_dir / "b.txt").read_bytes() == data_b
    assert (work_dir / "out").is_dir()


def test_materialize_job_rejects_relpath_escaping_work_dir(db, tmp_path):
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data = b"evil-content"
    src = make_src(tmp_path, "src-evil.bin", data)
    sha256 = cache.ingest(src)
    manifest = [{"relpath": "../evil.txt", "sha256": sha256, "size": len(data)}]

    work_dir = tmp_path / "job2"
    with pytest.raises(ValueError):
        materialize_job(cache, manifest, work_dir)

    assert not (tmp_path / "evil.txt").exists()


def test_materialize_job_prevalidates_all_relpaths_before_writing_any(db, tmp_path):
    # #2: манифест [ok, ok, evil] не должен успеть материализовать оба
    # "ok"-файла до того, как обнаружился evil-relpath — валидация
    # двухпроходная, ValueError до какой-либо записи
    cache = FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)
    data_a = b"ok-a-content"
    data_b = b"ok-b-content"
    src_a = make_src(tmp_path, "src-ok-a.bin", data_a)
    src_b = make_src(tmp_path, "src-ok-b.bin", data_b)
    sha_a = cache.ingest(src_a)
    sha_b = cache.ingest(src_b)
    manifest = [
        {"relpath": "a.txt", "sha256": sha_a, "size": len(data_a)},
        {"relpath": "b.txt", "sha256": sha_b, "size": len(data_b)},
        {"relpath": "../evil.txt", "sha256": sha_a, "size": len(data_a)},
    ]

    work_dir = tmp_path / "job3"
    with pytest.raises(ValueError):
        materialize_job(cache, manifest, work_dir)

    assert not (work_dir / "a.txt").exists()
    assert not (work_dir / "b.txt").exists()
    assert not (tmp_path / "evil.txt").exists()
