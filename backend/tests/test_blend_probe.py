import os
import pytest
from rman import blend_probe

GOOD = """Blender 4.4.3
Read blend: C:/x/scene.blend
RMAN_PROBE_BEGIN
{"file_version": "4.4.3", "scenes": [{"name": "Scene", "frame_start": 1, "frame_end": 250, "camera": "Camera", "engine": "CYCLES", "output_path": "//render/", "file_format": "PNG"}]}
RMAN_PROBE_END
Blender quit
"""


def test_parse_good_output():
    data = blend_probe.parse_probe_output(GOOD)
    assert data["file_version"] == "4.4.3"
    assert data["scenes"][0]["name"] == "Scene"
    assert data["scenes"][0]["frame_end"] == 250


def test_parse_missing_markers_raises():
    with pytest.raises(blend_probe.ProbeError) as e:
        blend_probe.parse_probe_output("Error: cannot read file\nBlender quit\n")
    assert "Blender quit" in e.value.details


def test_parse_broken_json_raises():
    text = "RMAN_PROBE_BEGIN\n{broken\nRMAN_PROBE_END\n"
    with pytest.raises(blend_probe.ProbeError):
        blend_probe.parse_probe_output(text)


def test_run_probe_surfaces_stderr_in_details(tmp_path):
    import sys
    fake = tmp_path / "fake_blend.py"
    fake.write_text("import sys; sys.stderr.write('Error: kaboom'); sys.exit(1)",
                    encoding="utf-8")
    with pytest.raises(blend_probe.ProbeError) as e:
        blend_probe.run_probe(sys.executable, str(fake), timeout=30)
    assert "kaboom" in e.value.details


@pytest.mark.skipif(
    not os.environ.get("RMAN_TEST_BLENDER"),
    reason="set RMAN_TEST_BLENDER=<path to blender.exe> to run")
def test_real_probe(tmp_path):
    exe = os.environ["RMAN_TEST_BLENDER"]
    # Blender без файла открывает дефолтную сцену — probe по ней
    proc_data = blend_probe.parse_probe_output(
        __import__("subprocess").run(
            [exe, "-b", "--python", str(blend_probe.SCRIPT_PATH)],
            capture_output=True, text=True, timeout=120,
            encoding="utf-8", errors="replace").stdout)
    assert proc_data["scenes"][0]["name"] == "Scene"
