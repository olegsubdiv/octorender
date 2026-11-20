from rman import render_script, renderer


def test_skip_existing_flags_present_by_default():
    s = render_script.build_pre_script()
    assert "use_overwrite = False" in s
    assert "use_placeholder = True" in s
    assert "bpy.data.scenes" in s


def test_skip_existing_off_omits_flags():
    s = render_script.build_pre_script(skip_existing=False)
    assert "use_overwrite" not in s
    assert "use_placeholder" not in s


def test_preview_dir_is_embedded_as_literal():
    s = render_script.build_pre_script(preview_dir=r"C:\data\previews",
                                       job_id="abc")
    assert repr(r"C:\data\previews") in s      # без экранирования путь сломался бы
    assert "render_write" in s
    assert "abc" in s


def test_no_preview_handler_without_dir():
    assert "_rman_preview_write" not in render_script.build_pre_script()


def test_build_args_uses_given_pre_script():
    args = renderer.build_args("b.exe", "s.blend", None, 1, 2, pre_script="PS")
    assert args[args.index("--python-expr") + 1] == "PS"


def test_build_args_defaults_to_generated_script():
    args = renderer.build_args("b.exe", "s.blend", None, 1, 2)
    assert args[args.index("--python-expr") + 1] == render_script.build_pre_script()


def test_frame_markers_always_present_and_compile():
    # Blender 5.0.0 без «Fra:» — маркеры кадра нужны ВСЕГДА, не только для EXR
    for s in (render_script.build_pre_script(),
              render_script.build_pre_script(skip_existing=False),
              render_script.build_pre_script(preview_dir=r"C:\data\previews", job_id="abc")):
        assert "RMAN_FRAME" in s and "RMAN_SAVED" in s
        assert "render_pre.append" in s and "render_write.append" in s
        compile(s, "<pre-script>", "exec")
