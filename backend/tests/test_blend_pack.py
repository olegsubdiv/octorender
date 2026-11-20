import pytest

from rman import blend_pack


def test_parse_ok():
    out = "junk\nRMAN_PACK_BEGIN\n{\"ok\": true}\nRMAN_PACK_END\ntail"
    blend_pack.parse_pack_output(out)  # не бросает


def test_parse_no_markers_raises():
    with pytest.raises(blend_pack.PackError) as e:
        blend_pack.parse_pack_output("Blender crashed miserably")
    assert "упаковать" in str(e.value).lower()
    assert "crashed" in e.value.details


def test_parse_bad_json_raises():
    out = "RMAN_PACK_BEGIN\nnot-json\nRMAN_PACK_END"
    with pytest.raises(blend_pack.PackError):
        blend_pack.parse_pack_output(out)
