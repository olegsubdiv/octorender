"""Упаковка/распаковка портативных сборок Blender и их p2p-раздача.

Идея: любой узел, у которого установлен нужный Blender, может по запросу
запаковать папку установки в zip и раздать его как обычный файл через
`FileCache`/`download_file` — остальным узлам не нужно ставить Blender
вручную, достаточно скачать и распаковать архив в `<data>/blenders/<maj.min>/`.
"""

import hashlib
import os
import shutil
import uuid
import zipfile
from pathlib import Path

from .files import FileCache, download_file as _default_download
from .security import FarmAuth

_CHUNK_SIZE = 1024 * 1024  # 1 MB


def version_key(version: str) -> str:
    """"5.2.1" -> "5.2"; "5.2" остаётся "5.2" (первые две компоненты)."""
    parts = version.split(".")
    return ".".join(parts[:2])


def _hash_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def pack_installed(install_dir: Path, out_zip: Path) -> str:
    """Упаковывает папку установки Blender в zip (относительные пути).

    Пишет во временный файл рядом с целью и атомарно переименовывает
    (`os.replace`), чтобы конкурентный/повторный запрос не увидел
    недописанный архив. Возвращает sha256 итогового файла.
    """
    install_dir = Path(install_dir)
    out_zip = Path(out_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_zip.parent / f".tmp-{uuid.uuid4().hex}"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(install_dir.rglob("*")):
                if path.is_file():
                    zf.write(path, arcname=str(path.relative_to(install_dir)))
        os.replace(tmp, out_zip)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return _hash_file(out_zip)


def unpack(zip_path: Path, dest_dir: Path) -> None:
    """Распаковывает архив в `dest_dir` с защитой от zip-slip."""
    zip_path = Path(zip_path)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for name in zf.namelist():
            target = (dest_dir / name).resolve()
            if not target.is_relative_to(dest_resolved):
                raise ValueError("Архив содержит небезопасные пути")
        zf.extractall(dest_dir)


def _default_fetch_info(peer: dict, version: str):
    import httpx
    base = f"http://{peer['address']}:{peer['api_port']}"
    url = f"{base}/api/net/blender/{version}"
    resp = httpx.get(url, timeout=600, auth=FarmAuth())
    if resp.status_code != 200:
        return None
    return resp.json()


def ensure_blender(version: str, blenders_dir: Path, cache: FileCache, peers: list[dict],
                    fetch_info=None, download=None) -> Path | None:
    """Гарантирует наличие сборки Blender для `version` под `blenders_dir`.

    Если `<blenders_dir>/<maj.min>/` уже содержит blender.exe — возвращает
    путь к нему без сетевых обращений. Иначе опрашивает `peers` по очереди:
    `fetch_info(peer, version) -> {"sha256","size"} | None`; если пир знает
    архив — скачивает его (`download(cache, peer, sha256) -> bool`) и
    распаковывает. Возвращает None, если ни один пир не смог помочь.
    """
    if fetch_info is None:
        fetch_info = _default_fetch_info
    if download is None:
        download = _default_download

    blenders_dir = Path(blenders_dir)
    key = version_key(version)
    dest = blenders_dir / key

    if dest.exists():
        found = next(dest.rglob("blender.exe"), None)
        if found is not None:
            return found

    for peer in peers:
        try:
            # #5(i): один плохой/недоступный пир (битый архив, обрыв сети,
            # что угодно) не должен обрушивать весь ensure_blender —
            # переходим к следующему пиру и пробуем его
            info = fetch_info(peer, version)
            if not info:
                continue
            sha256 = info["sha256"]
            if not cache.has(sha256):
                if not download(cache, peer, sha256):
                    continue
            # #5(ii): атомарная установка — распаковываем во временную папку
            # рядом с dest и только после успеха переименовываем её в dest.
            # Частично распакованный (или вовсе не распакованный из-за
            # битого архива) каталог никогда не становится "живым" dest.
            tmp_dest = dest.with_name(dest.name + ".tmp")
            if tmp_dest.exists():
                shutil.rmtree(tmp_dest, ignore_errors=True)
            unpack(cache.path_of(sha256), tmp_dest)
            # #4: validate-before-rename — архив мог быть валидным zip, но
            # не содержать blender.exe вовсе (неполная/чужая упаковка).
            # Проверяем ДО rename, пока мусор ещё лежит в .tmp: не находим —
            # считаем этого пира неудачным (следующий пир может отдать
            # рабочий архив) и подчищаем tmp, вместо того чтобы сделать
            # такой каталог "живым" dest.
            if next(tmp_dest.rglob("blender.exe"), None) is None:
                shutil.rmtree(tmp_dest, ignore_errors=True)
                continue
            if dest.exists():
                # конкурентная установка уже успела завершиться первой —
                # используем её, а свежераспакованную копию выбрасываем
                shutil.rmtree(tmp_dest, ignore_errors=True)
            else:
                os.rename(tmp_dest, dest)
            found = next(dest.rglob("blender.exe"), None)
            if found is not None:
                return found
        except Exception:
            continue

    return None
