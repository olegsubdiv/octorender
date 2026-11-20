import re
import subprocess
from pathlib import Path

DEFAULT_BASES = [Path("C:/Program Files/Blender Foundation")]
_VERSION_RE = re.compile(r"Blender (\d+\.\d+\.\d+)")
_CACHED_DIR_RE = re.compile(r"^\d+\.\d+$")


def parse_version_output(text: str) -> str | None:
    m = _VERSION_RE.search(text)
    return m.group(1) if m else None


def detect_version(exe: Path) -> str | None:
    try:
        out = subprocess.run(
            [str(exe), "-v"], capture_output=True, text=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_version_output(out.stdout)


def _version_key(v: str):
    return tuple(int(x) for x in v.split("."))


def scan(extra_paths: list[str], bases: list[Path] | None = None,
         cached_dir: Path | None = None) -> list[dict]:
    candidates: list[Path] = []
    for base in (bases if bases is not None else DEFAULT_BASES):
        if base.exists():
            candidates.extend(sorted(base.glob("Blender */blender.exe")))
    candidates.extend(Path(p) for p in extra_paths)

    result, seen = [], set()
    for exe in candidates:
        if not exe.exists():
            continue
        version = detect_version(exe)
        if not version or version in seen:
            continue
        seen.add(version)
        result.append({"id": version, "version": version, "path": str(exe)})

    if cached_dir is not None and cached_dir.exists():
        for sub in sorted(cached_dir.iterdir()):
            if not sub.is_dir():
                continue
            if not _CACHED_DIR_RE.match(sub.name):
                # E: посторонняя папка (не "maj.min") под cached_dir не
                # должна крашить сортировку версий (_version_key делает
                # int() по точкам) — игнорируем её
                continue
            exe = next(sub.rglob("blender.exe"), None)
            if exe is None:
                continue
            version = sub.name  # "maj.min"
            if version in seen:
                continue
            seen.add(version)
            result.append({"id": f"cached-{sub.name}", "version": version,
                           "path": str(exe)})

    result.sort(key=lambda b: _version_key(b["version"]), reverse=True)
    return result


def pick_default(blenders: list[dict], file_version: str | None) -> dict | None:
    if not blenders:
        return None
    if file_version:
        mm = ".".join(file_version.split(".")[:2])
        for b in blenders:
            if b["version"] == mm or b["version"].startswith(mm + "."):
                return b
    return blenders[0]
