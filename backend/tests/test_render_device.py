import sys
from types import SimpleNamespace

import pytest

from rman import render_device
from rman.renderer import build_args


def test_explicit_gpu_selection_matches_id_and_disables_other_devices(monkeypatch):
    selected = SimpleNamespace(type="OPTIX", id="pci:02", name="Same Model", use=False)
    other = SimpleNamespace(type="OPTIX", id="pci:01", name="Same Model", use=True)
    cpu = SimpleNamespace(type="CPU", id="cpu", name="CPU", use=True)
    prefs = SimpleNamespace(
        compute_device_type="NONE", devices=[other, selected, cpu],
        get_devices_for_type=lambda backend: [other, selected, cpu],
    )
    scene = SimpleNamespace(render=SimpleNamespace(engine="CYCLES"),
                            cycles=SimpleNamespace(device="CPU"))
    preferences = SimpleNamespace(addons={"cycles": SimpleNamespace(preferences=prefs)})
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace(
        context=SimpleNamespace(scene=scene, preferences=preferences)))

    exec(render_device.build_script("GPU:OPTIX:pci:02"), {})
    assert scene.cycles.device == "GPU"
    assert prefs.compute_device_type == "OPTIX"
    assert [device.use for device in prefs.devices] == [False, True, False]

    with pytest.raises(RuntimeError, match="Выбранная видеокарта недоступна"):
        exec(render_device.build_script("GPU:OPTIX:missing"), {})


def test_render_device_override_runs_after_explicit_engine_but_before_render():
    auto = render_device.build_script("AUTO")
    cpu = render_device.build_script("CPU")
    assert not auto
    args = build_args("blender.exe", "test.blend", "Scene", 1, 1,
                      extra_args=["-E", "CYCLES"], device_script=cpu)
    assert args[args.index("-E"):] == [
        "-E", "CYCLES", "--python-exit-code", "23", "--python-expr", cpu,
        "-s", "1", "-e", "1", "-a",
    ]
