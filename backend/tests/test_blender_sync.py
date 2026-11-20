import hashlib
import zipfile
from pathlib import Path

import pytest
from rman.db import Database
from rman.net import blender_sync as bs
from rman.net.files import FileCache


def _hash_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


# --- version_key -----------------------------------------------------------


def test_version_key_truncates_patch():
    assert bs.version_key("5.2.1") == "5.2"


def test_version_key_already_short():
    assert bs.version_key("5.2") == "5.2"


def test_version_key_other():
    assert bs.version_key("4.4.3") == "4.4"


# --- pack/unpack roundtrip ---------------------------------------------------


def _make_install(tmp_path: Path) -> Path:
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "blender.exe").write_bytes(b"fake-exe-bytes")
    (install_dir / "readme.txt").write_text("hello", encoding="utf-8")
    sub = install_dir / "2.93" / "python" / "lib"
    sub.mkdir(parents=True)
    (sub / "site.py").write_text("import sys", encoding="utf-8")
    (install_dir / "2.93" / "empty.bin").write_bytes(b"")
    return install_dir


def test_pack_unpack_roundtrip(tmp_path):
    install_dir = _make_install(tmp_path)
    out_zip = tmp_path / "out" / "blender-4.4.zip"

    sha256 = bs.pack_installed(install_dir, out_zip)

    assert out_zip.exists()
    assert sha256 == _hash_file(out_zip)

    dest_dir = tmp_path / "unpacked"
    bs.unpack(out_zip, dest_dir)

    for rel in ["blender.exe", "readme.txt", "2.93/python/lib/site.py", "2.93/empty.bin"]:
        src = install_dir / rel
        dst = dest_dir / rel
        assert dst.exists(), rel
        assert dst.read_bytes() == src.read_bytes()


def test_pack_hash_valid_on_repeat_pack(tmp_path):
    # zip не детерминирован по таймстампам, поэтому не сравниваем два хэша
    # между собой — только что каждый хэш валиден для своего файла
    install_dir = _make_install(tmp_path)
    zip1 = tmp_path / "a.zip"
    zip2 = tmp_path / "b.zip"
    h1 = bs.pack_installed(install_dir, zip1)
    h2 = bs.pack_installed(install_dir, zip2)
    assert h1 == _hash_file(zip1)
    assert h2 == _hash_file(zip2)


def test_unpack_creates_dest_parents(tmp_path):
    install_dir = _make_install(tmp_path)
    out_zip = tmp_path / "out.zip"
    bs.pack_installed(install_dir, out_zip)
    dest_dir = tmp_path / "a" / "b" / "c"
    bs.unpack(out_zip, dest_dir)
    assert (dest_dir / "blender.exe").exists()


# --- unpack zip-slip guard ----------------------------------------------------


def test_unpack_rejects_zip_slip(tmp_path):
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../evil.txt", "pwned")

    dest_dir = tmp_path / "dest"
    with pytest.raises(ValueError):
        bs.unpack(evil_zip, dest_dir)

    assert not (tmp_path / "evil.txt").exists()


def test_unpack_rejects_absolute_path(tmp_path):
    evil_zip = tmp_path / "evil_abs.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        # zipfile normalizes absolute paths on some platforms when writing,
        # so we craft the entry name directly via ZipInfo to keep the leading
        # separator intact.
        zi = zipfile.ZipInfo("/evil_abs.txt")
        zf.writestr(zi, "pwned")

    dest_dir = tmp_path / "dest_abs"
    with pytest.raises(ValueError):
        bs.unpack(evil_zip, dest_dir)


# --- ensure_blender -----------------------------------------------------------


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "t.sqlite3")


@pytest.fixture
def cache(db, tmp_path):
    return FileCache(db, tmp_path / "cache", limit_bytes=10 ** 9)


def test_ensure_blender_local_hit_no_network(tmp_path, cache):
    blenders_dir = tmp_path / "blenders"
    local_exe = blenders_dir / "5.2" / "blender.exe"
    local_exe.parent.mkdir(parents=True)
    local_exe.write_bytes(b"local-blender")

    def fail_fetch(peer, version):
        raise AssertionError("fetch_info should not be called when local copy exists")

    result = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[{"node_id": "p"}],
                               fetch_info=fail_fetch)

    assert result == local_exe


def test_ensure_blender_downloads_and_unpacks(tmp_path, cache):
    blenders_dir = tmp_path / "blenders"
    install_dir = _make_install(tmp_path)
    src_zip = tmp_path / "src.zip"
    sha256 = bs.pack_installed(install_dir, src_zip)

    peer = {"node_id": "p1", "address": "peer", "api_port": 1}

    def fake_fetch_info(peer_, version):
        assert peer_ == peer
        assert version == "5.2.1"
        return {"sha256": sha256, "size": src_zip.stat().st_size}

    downloaded = []

    def fake_download(cache_, peer_, sha256_):
        downloaded.append((peer_, sha256_))
        cache_.ingest(src_zip)
        return True

    result = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[peer],
                               fetch_info=fake_fetch_info, download=fake_download)

    expected = blenders_dir / "5.2" / "blender.exe"
    assert result == expected
    assert expected.read_bytes() == (install_dir / "blender.exe").read_bytes()
    assert downloaded == [(peer, sha256)]

    # second call now takes the local branch — no fetch_info call
    def fail_fetch(peer_, version):
        raise AssertionError("should not be called on second run")

    result2 = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[peer],
                                fetch_info=fail_fetch)
    assert result2 == expected


def test_ensure_blender_skips_download_if_already_cached(tmp_path, cache):
    blenders_dir = tmp_path / "blenders"
    install_dir = _make_install(tmp_path)
    src_zip = tmp_path / "src.zip"
    sha256 = bs.pack_installed(install_dir, src_zip)
    cache.ingest(src_zip)  # already in cache

    peer = {"node_id": "p1", "address": "peer", "api_port": 1}

    def fake_fetch_info(peer_, version):
        return {"sha256": sha256, "size": src_zip.stat().st_size}

    def fail_download(cache_, peer_, sha256_):
        raise AssertionError("download should not be called when hash already cached")

    result = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[peer],
                               fetch_info=fake_fetch_info, download=fail_download)

    assert result == blenders_dir / "5.2" / "blender.exe"


def test_ensure_blender_no_peer_has_it_returns_none(tmp_path, cache):
    blenders_dir = tmp_path / "blenders"
    peer = {"node_id": "p1", "address": "peer", "api_port": 1}

    def fake_fetch_info(peer_, version):
        return None

    result = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[peer],
                               fetch_info=fake_fetch_info)

    assert result is None


def test_ensure_blender_corrupt_zip_from_first_peer_falls_back_to_second(tmp_path, cache):
    # #5(i): первый пир отдал битый архив — unpack бросает исключение;
    # ensure_blender не должен падать целиком, а перейти к следующему пиру
    blenders_dir = tmp_path / "blenders"
    install_dir = _make_install(tmp_path)
    good_zip = tmp_path / "good.zip"
    good_sha = bs.pack_installed(install_dir, good_zip)

    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"this is not a zip file at all")
    bad_sha = hashlib.sha256(bad_zip.read_bytes()).hexdigest()

    peer1 = {"node_id": "p1", "address": "peer1", "api_port": 1}
    peer2 = {"node_id": "p2", "address": "peer2", "api_port": 2}

    def fake_fetch_info(peer_, version):
        if peer_ is peer1:
            return {"sha256": bad_sha, "size": bad_zip.stat().st_size}
        return {"sha256": good_sha, "size": good_zip.stat().st_size}

    def fake_download(cache_, peer_, sha256_):
        if peer_ is peer1:
            cache_.ingest(bad_zip)
        else:
            cache_.ingest(good_zip)
        return True

    result = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[peer1, peer2],
                               fetch_info=fake_fetch_info, download=fake_download)

    expected = blenders_dir / "5.2" / "blender.exe"
    assert result == expected
    assert expected.read_bytes() == (install_dir / "blender.exe").read_bytes()


def test_ensure_blender_all_peers_bad_leaves_no_dest_dir(tmp_path, cache):
    # #5(ii): ни один пир не дал рабочий архив — частично распакованная
    # (или вовсе не распакованная) папка никогда не должна стать "живой"
    # dest — иначе следующий вызов примет мусор за установленный Blender
    blenders_dir = tmp_path / "blenders"
    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"this is not a zip file at all")
    bad_sha = hashlib.sha256(bad_zip.read_bytes()).hexdigest()

    peer1 = {"node_id": "p1", "address": "peer1", "api_port": 1}
    peer2 = {"node_id": "p2", "address": "peer2", "api_port": 2}

    def fake_fetch_info(peer_, version):
        return {"sha256": bad_sha, "size": bad_zip.stat().st_size}

    def fake_download(cache_, peer_, sha256_):
        cache_.ingest(bad_zip)
        return True

    result = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[peer1, peer2],
                               fetch_info=fake_fetch_info, download=fake_download)

    dest = blenders_dir / "5.2"
    assert result is None
    assert dest.exists() is False


def test_ensure_blender_missing_exe_in_archive_falls_back_to_next_peer(tmp_path, cache):
    # #4: validate-before-rename — первый пир отдаёт валидный zip, но БЕЗ
    # blender.exe внутри (неполная/чужая упаковка); ensure_blender должен
    # обнаружить это ДО rename в dest, посчитать пира неудачным, подчистить
    # tmp и перейти ко второму (полноценному) пиру
    blenders_dir = tmp_path / "blenders"
    install_dir = _make_install(tmp_path)
    good_zip = tmp_path / "good.zip"
    good_sha = bs.pack_installed(install_dir, good_zip)

    incomplete_dir = tmp_path / "incomplete"
    incomplete_dir.mkdir()
    (incomplete_dir / "readme.txt").write_text("no exe in here", encoding="utf-8")
    incomplete_zip = tmp_path / "incomplete.zip"
    incomplete_sha = bs.pack_installed(incomplete_dir, incomplete_zip)

    peer1 = {"node_id": "p1", "address": "peer1", "api_port": 1}
    peer2 = {"node_id": "p2", "address": "peer2", "api_port": 2}

    def fake_fetch_info(peer_, version):
        if peer_ is peer1:
            return {"sha256": incomplete_sha, "size": incomplete_zip.stat().st_size}
        return {"sha256": good_sha, "size": good_zip.stat().st_size}

    def fake_download(cache_, peer_, sha256_):
        if peer_ is peer1:
            cache_.ingest(incomplete_zip)
        else:
            cache_.ingest(good_zip)
        return True

    result = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[peer1, peer2],
                               fetch_info=fake_fetch_info, download=fake_download)

    expected = blenders_dir / "5.2" / "blender.exe"
    assert result == expected
    assert expected.read_bytes() == (install_dir / "blender.exe").read_bytes()
    # no leftover tmp dir from the failed first (exe-less) attempt
    assert not (blenders_dir / "5.2.tmp").exists()


def test_ensure_blender_download_failure_tries_next_peer(tmp_path, cache):
    blenders_dir = tmp_path / "blenders"
    install_dir = _make_install(tmp_path)
    src_zip = tmp_path / "src.zip"
    sha256 = bs.pack_installed(install_dir, src_zip)

    peer1 = {"node_id": "p1", "address": "peer1", "api_port": 1}
    peer2 = {"node_id": "p2", "address": "peer2", "api_port": 2}

    def fake_fetch_info(peer_, version):
        return {"sha256": sha256, "size": src_zip.stat().st_size}

    def fake_download(cache_, peer_, sha256_):
        if peer_ is peer1:
            return False
        cache_.ingest(src_zip)
        return True

    result = bs.ensure_blender("5.2.1", blenders_dir, cache, peers=[peer1, peer2],
                               fetch_info=fake_fetch_info, download=fake_download)

    assert result == blenders_dir / "5.2" / "blender.exe"
