from rman import tokens


# --- has_tokens ---

def test_has_tokens_true_for_known_token():
    assert tokens.has_tokens("//render/{scene}/") is True


def test_has_tokens_false_without_tokens():
    assert tokens.has_tokens("//render/flat/") is False


def test_has_tokens_false_for_empty_or_none():
    assert tokens.has_tokens("") is False
    assert tokens.has_tokens(None) is False


def test_has_tokens_false_for_unknown_token_only():
    # {node} отброшен насовсем (решение этапа A) — не считается токеном
    assert tokens.has_tokens("//render/{node}/") is False


# --- resolve: каждый токен по отдельности ---

def _job(**over):
    base = {"blend_path": "C:/proj/shot.blend", "scene": "Shot",
           "view_layer": "ViewLayer", "camera": "Camera", "engine": "CYCLES"}
    base.update(over)
    return base


def test_resolve_blend_token_is_file_stem():
    assert tokens.resolve("{blend}", _job()) == "shot"


def test_resolve_blend_token_strips_directory_too():
    assert tokens.resolve("{blend}", _job(blend_path="C:/a/b/proj.blend")) == "proj"


def test_resolve_scene_token():
    assert tokens.resolve("{scene}", _job()) == "Shot"


def test_resolve_view_layer_token():
    assert tokens.resolve("{view_layer}", _job()) == "ViewLayer"


def test_resolve_camera_token():
    assert tokens.resolve("{camera}", _job()) == "Camera"


def test_resolve_engine_token_lowercased():
    assert tokens.resolve("{engine}", _job(engine="CYCLES")) == "cycles"


def test_resolve_multiple_tokens_in_one_template():
    out = tokens.resolve("//render/{scene}/{camera}_{engine}/", _job())
    assert out == "//render/Shot/Camera_cycles/"


# --- None-поля -> "" ---

def test_resolve_none_scene_is_empty_string():
    assert tokens.resolve("{scene}", _job(scene=None)) == ""


def test_resolve_none_view_layer_is_empty_string():
    assert tokens.resolve("{view_layer}", _job(view_layer=None)) == ""


def test_resolve_none_camera_is_empty_string():
    assert tokens.resolve("{camera}", _job(camera=None)) == ""


def test_resolve_none_engine_is_empty_string():
    assert tokens.resolve("{engine}", _job(engine=None)) == ""


def test_resolve_none_blend_path_is_empty_stem():
    assert tokens.resolve("{blend}", _job(blend_path=None)) == ""


def test_resolve_missing_keys_default_to_empty_string():
    # job_row без части полей (например, легаси-строка) — .get() не падает
    assert tokens.resolve("{camera}_{view_layer}", {}) == "_"


# --- неизвестный токен остаётся литералом ---

def test_resolve_unknown_token_stays_literal():
    assert tokens.resolve("{node}", _job()) == "{node}"


def test_resolve_unknown_token_mixed_with_known():
    out = tokens.resolve("{scene}/{node}/{camera}", _job())
    assert out == "Shot/{node}/Camera"


def test_resolve_template_without_tokens_unchanged():
    assert tokens.resolve("//render/flat/", _job()) == "//render/flat/"
