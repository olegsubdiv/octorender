from rman.render_parse import parse_line


def test_frame_line():
    line = "Fra:12 Mem:120.05M (Peak 130.10M) | Time:00:01.02 | Syncing Cube"
    assert parse_line(line) == {"type": "frame", "frame": 12}


def test_cycles_sample_progress():
    import pytest
    line = ("Fra:3 Mem:512.00M (Peak 600.00M) | Time:00:12.40 | Remaining:01:10.20 | "
            "Mem:400.00M, Peak:500.00M | Scene, ViewLayer | Sample 128/512")
    evt = parse_line(line)
    assert evt["type"] == "progress"
    assert (evt["frame"], evt["sample"], evt["total"]) == (3, 128, 512)
    assert evt["remaining_s"] == pytest.approx(70.2)
    assert evt["mem"] == "512.00M"


def test_saved_line():
    line = "Saved: 'C:\\renders\\shot_0012.png'"
    assert parse_line(line) == {"type": "saved", "path": "C:\\renders\\shot_0012.png"}


def test_error_line():
    line = "Error: Cannot read file 'C:\\missing.blend': No such file or directory"
    evt = parse_line(line)
    assert evt["type"] == "error"
    assert "Cannot read file" in evt["message"]


def test_noise_returns_none():
    assert parse_line("Blender 4.4.3 (hash abc123)") is None
    assert parse_line("") is None
    assert parse_line("Blender quit") is None


def test_sample_with_trailing_text_still_progress():
    line = ("Fra:3 Mem:512.00M | Scene, ViewLayer | Sample 128/512, Denoising")
    evt = parse_line(line)
    assert (evt["type"], evt["frame"], evt["sample"], evt["total"]) == \
        ("progress", 3, 128, 512)
    assert evt["remaining_s"] is None
    assert evt["mem"] == "512.00M"


def test_bare_sample_line_without_fra_is_none():
    assert parse_line("Sample 10/64") is None


def test_saved_with_trailing_time_suffix():
    line = "Saved: 'C:\\renders\\shot_0012.png' Time: 00:01.50 (Saving: 00:00.05)"
    assert parse_line(line) == {"type": "saved", "path": "C:\\renders\\shot_0012.png"}


def test_blender5_prefixed_fra_line():
    line = "00:02.359  render           | Fra: 1 | Mem: 1M | Updating Images"
    assert parse_line(line) == {"type": "frame", "frame": 1}


def test_blender5_sample_progress():
    import pytest
    line = ("01:29.734  render           | Fra: 45 | Remaining: 00:01.51 | "
            "Mem: 1241M | Sample 1/16")
    evt = parse_line(line)
    assert evt["type"] == "progress"
    assert (evt["frame"], evt["sample"], evt["total"]) == (45, 1, 16)
    assert evt["remaining_s"] == pytest.approx(1.51)
    assert evt["mem"] == "1241M"


def test_blender5_saved_line():
    line = ("00:04.219  render           | Saved: 'F:\\render\\test1_0001.png'")
    assert parse_line(line) == {"type": "saved",
                                "path": "F:\\render\\test1_0001.png"}


def test_blender5_skipping_line():
    line = ('00:01.000  render           | '
            'skipping existing frame "F:\\render\\test1_0001.png"')
    assert parse_line(line) == {"type": "skipped",
                                "path": "F:\\render\\test1_0001.png", "frame": 1}


def test_blender5_noise_returns_none():
    line = "00:04.219  render           | Time: 00:02.13 (Saving: 00:00.20)"
    assert parse_line(line) is None


def test_skipping_existing_frame_line():
    line = 'skipping existing frame "C:\\renders\\shot_0007.png"'
    assert parse_line(line) == {"type": "skipped",
                                "path": "C:\\renders\\shot_0007.png", "frame": 7}


def test_skipping_existing_frame_without_number():
    line = 'skipping existing frame "C:\\renders\\noname.png"'
    assert parse_line(line) == {"type": "skipped",
                                "path": "C:\\renders\\noname.png", "frame": None}


# --- Blender 5.0.0 (worker 2026-09-21): без «Fra:» + маркеры пре-скрипта

def test_blender50_sample_progress_without_fra():
    import pytest
    line = ("00:16.531  render           | Remaining: 18:24.91 | Mem: 6509M | "
            "Rendered 0/4 Tiles, Sample 1/128")
    evt = parse_line(line)
    assert evt["type"] == "progress"
    assert evt["frame"] is None
    assert (evt["sample"], evt["total"]) == (1, 128)
    assert evt["remaining_s"] == pytest.approx(18 * 60 + 24.91)
    assert evt["mem"] == "6509M"


def test_blender50_sample_zero_with_mem_only():
    evt = parse_line("00:12.141  render           | Mem: 6509M | Rendered 0/4 Tiles, Sample 0/128")
    assert evt["type"] == "progress" and evt["frame"] is None
    assert (evt["sample"], evt["total"], evt["remaining_s"]) == (0, 128, None)


def test_rman_markers_from_pre_script():
    assert parse_line("RMAN_FRAME 8") == {"type": "frame", "frame": 8}
    assert parse_line("RMAN_SAVED 'C:\\out\\frame_0008.png'") == {
        "type": "saved", "path": "C:\\out\\frame_0008.png"}
