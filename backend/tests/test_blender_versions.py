from pathlib import Path
from rman import blender_versions as bv


def test_parse_version_output():
    out = "Blender 4.4.3\n\tbuild date: 2025-05-01\n"
    assert bv.parse_version_output(out) == "4.4.3"
    assert bv.parse_version_output("garbage") is None


def test_scan_finds_exes_in_bases(tmp_path, monkeypatch):
    exe = tmp_path / "Blender 4.4" / "blender.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    monkeypatch.setattr(bv, "detect_version", lambda p: "4.4.3")
    found = bv.scan([], bases=[tmp_path])
    assert found == [{"id": "4.4.3", "version": "4.4.3", "path": str(exe)}]


def test_scan_dedupes_and_sorts(tmp_path, monkeypatch):
    paths = []
    for name in ["Blender 3.6", "Blender 4.4", "Blender 4.4 copy"]:
        exe = tmp_path / name / "blender.exe"
        exe.parent.mkdir()
        exe.write_bytes(b"")
        paths.append(exe)
    versions = {str(paths[0]): "3.6.14", str(paths[1]): "4.4.3", str(paths[2]): "4.4.3"}
    monkeypatch.setattr(bv, "detect_version", lambda p: versions[str(p)])
    found = bv.scan([], bases=[tmp_path])
    assert [b["version"] for b in found] == ["4.4.3", "3.6.14"]


def test_scan_includes_cached_blenders(tmp_path):
    cached_dir = tmp_path / "blenders"
    exe = cached_dir / "5.2" / "blender.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    found = bv.scan([], bases=[], cached_dir=cached_dir)
    assert found == [{"id": "cached-5.2", "version": "5.2", "path": str(exe)}]


def test_scan_ignores_non_version_cached_dirs(tmp_path):
    # E: посторонняя папка под cached_dir (не "maj.min") не должна крашить
    # сортировку версий (_version_key делает int() по точкам) — игнорируем её
    cached_dir = tmp_path / "blenders"
    garbage = cached_dir / "not-a-version"
    exe = garbage / "blender.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    found = bv.scan([], bases=[], cached_dir=cached_dir)
    assert found == []


def test_pick_default_prefers_file_major_minor():
    blenders = [{"id": "4.4.3", "version": "4.4.3", "path": "a"},
                {"id": "3.6.14", "version": "3.6.14", "path": "b"}]
    assert bv.pick_default(blenders, "3.6.2")["version"] == "3.6.14"
    assert bv.pick_default(blenders, "4.2.0")["version"] == "4.4.3"
    assert bv.pick_default(blenders, None)["version"] == "4.4.3"
    assert bv.pick_default([], "4.4.0") is None


def test_pick_default_matches_bare_cached_version():
    # с одним элементом (только right) старый баг совпал бы с blenders[0] "по
    # случайности" и RED не был бы честным — поэтому wrong стоит первым
    wrong = {"id": "cached-9.9", "version": "9.9", "path": "z"}
    right = {"id": "cached-5.2", "version": "5.2", "path": "y"}
    blenders = [wrong, right]
    assert bv.pick_default(blenders, "5.2.1") == right
