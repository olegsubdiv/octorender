"""Локальный выбор устройства Cycles и опрос установленного Blender."""

import json
import subprocess
import threading
import time
from functools import lru_cache
from pathlib import Path

BACKENDS = ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL")
_PROBE_PREFIX = "RMAN_DEVICES "
_probe_lock = threading.Lock()


def valid_device(value: object) -> bool:
    if not isinstance(value, str) or not value.isprintable() or len(value) > 512:
        return False
    if value in ("AUTO", "CPU", "GPU"):
        return True
    parts = value.split(":", 2)
    return len(parts) == 3 and parts[0] == "GPU" and parts[1] in BACKENDS and bool(parts[2])


# Цикл и настройки работают в Python Blender. Запрашиваем доступные
# устройства на каждом backend, а не сохранённый (возможно устаревший)
# список preferences.devices. ID Blender переживает изменение порядка GPU.
_ENUMERATE = """
def _rman_devices(prefs, backend):
    return [device for device in prefs.get_devices_for_type(backend)
            if device.type == backend and getattr(device, "meets_driver_requirement", True)]
"""

_PROBE_SCRIPT = _ENUMERATE + """
import bpy
import json

addon = bpy.context.preferences.addons.get("cycles")
options = []
if addon:
    for backend in """ + repr(BACKENDS) + """:
        for device in _rman_devices(addon.preferences, backend):
            options.append({"value": "GPU:" + backend + ":" + device.id,
                            "name": device.name, "backend": backend})
print("RMAN_DEVICES " + json.dumps(options), flush=True)
"""


@lru_cache(maxsize=8)
def _probe(exe: str, mtime: int, size: int, window: int) -> list[dict]:
    completed = subprocess.run(
        [exe, "-b", "--python-exit-code", "23", "--python-expr", _PROBE_SCRIPT],
        capture_output=True, encoding="utf-8", errors="replace", timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True,
    )
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith(_PROBE_PREFIX):
            return json.loads(line[len(_PROBE_PREFIX):])
    raise ValueError("Нет списка устройств в выводе Blender")


def detect_devices(exe: str) -> list[dict]:
    path = Path(exe).resolve()
    stat = path.stat()
    # Одновременное открытие настроек не запускает несколько экземпляров Blender.
    with _probe_lock:
        return _probe(str(path), stat.st_mtime_ns, stat.st_size, int(time.monotonic() // 120))


_SET_DEVICE = """
import bpy


def _rman_set_device(scene, selection):
    if scene.render.engine != "CYCLES":
        return
    if selection == "CPU":
        scene.cycles.device = "CPU"
        print("RMAN_DEVICE CPU", flush=True)
        return

    prefs = bpy.context.preferences.addons["cycles"].preferences
    if selection == "GPU":
        # Сохраняем предпочтительный способ работы с GPU, заданный в Blender.
        backends = dict.fromkeys((prefs.compute_device_type, *{backends!r}))
        wanted = None
    else:
        _, backend, wanted = selection.split(":", 2)
        backends = (backend,)
    for backend in backends:
        if backend not in {backends!r}:
            continue
        devices = _rman_devices(prefs, backend)
        device = next((d for d in devices if wanted is None or d.id == wanted), None)
        if device is None:
            continue
        device_id, device_name = device.id, device.name
        prefs.compute_device_type = backend
        for entry in prefs.devices:
            entry.use = entry.type == backend and entry.id == device_id
        scene.cycles.device = "GPU"
        print("RMAN_DEVICE " + backend + " " + device_name, flush=True)
        return
    raise RuntimeError("Выбранная видеокарта недоступна в этой версии Blender. "
                       "Выберите другое устройство в настройках OctoRender на этом ПК.")


try:
    _rman_set_device(bpy.context.scene, {selection!r})
except Exception as exc:
    print("Error: Cycles: " + str(exc), flush=True)
    raise
"""


def build_script(value: object) -> str:
    if not valid_device(value) or value == "AUTO":
        return ""
    return _ENUMERATE + _SET_DEVICE.format(backends=BACKENDS, selection=value)
