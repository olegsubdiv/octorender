import json

from rman import variant_script


def test_empty_input_returns_empty_string():
    assert variant_script.build_variant_pre(None, None, None) == ""
    assert variant_script.build_variant_pre("", "", "") == ""
    assert variant_script.build_variant_pre(None, None, "[]") == ""
    assert variant_script.build_variant_pre(None, None, "null") == ""


def test_view_layer_only_compiles_and_has_marker():
    s = variant_script.build_variant_pre("ViewLayer 2", None, None)
    compile(s, "<variant-pre-script>", "exec")
    assert repr("ViewLayer 2") in s
    assert "RMAN_VARIANT_MISS view_layer=" in s
    assert "view_layers" in s


def test_camera_only_compiles_and_has_marker():
    s = variant_script.build_variant_pre(None, "Camera.001", None)
    compile(s, "<variant-pre-script>", "exec")
    assert repr("Camera.001") in s
    assert "RMAN_VARIANT_MISS camera=" in s
    assert "scene.camera" in s


def test_collections_only_compiles_and_has_marker():
    collections = json.dumps([{"name": "Props", "render": True},
                              {"name": "BG", "render": False}])
    s = variant_script.build_variant_pre(None, None, collections)
    compile(s, "<variant-pre-script>", "exec")
    assert "Props" in s
    assert "hide_render" in s
    assert "RMAN_VARIANT_MISS collection=" in s


def test_all_three_combined_compiles_and_keeps_order():
    collections = json.dumps([{"name": "Props", "render": True}])
    s = variant_script.build_variant_pre("Layer", "Cam", collections)
    compile(s, "<variant-pre-script>", "exec")
    # порядок из брифа: слой -> камера -> коллекции
    assert s.index("view_layers") < s.index("scene.camera") < s.index("hide_render")


def test_apostrophe_in_names_does_not_break_script():
    collections = json.dumps([{"name": "O'Brien's Set", "render": True}])
    s = variant_script.build_variant_pre("Layer's 2", "Cam's Camera", collections)
    compile(s, "<variant-pre-script>", "exec")
    assert repr("Layer's 2") in s
    assert repr("Cam's Camera") in s


def test_outer_try_except_wraps_whole_block():
    s = variant_script.build_variant_pre("Layer", None, None)
    assert "try:" in s
    assert "except Exception" in s
    assert "RMAN_VARIANT_ERROR" in s


def test_imports_bpy_since_placed_before_render_script_import():
    # композиция в _run_job ставит вариантную часть ПЕРЕД build_pre_script(),
    # который сам делает 'import bpy' — значит вариантная часть должна
    # импортировать bpy самостоятельно, иначе первая же строка упадёт с NameError
    s = variant_script.build_variant_pre("Layer", None, None)
    assert s.startswith("import bpy")
