import os
import platform
import subprocess
import threading

import psutil

from . import config

_gpu_lock = threading.Lock()
_gpu_cache: str | None = None
_gpu_checked = False


def gpu_name() -> str | None:
    global _gpu_cache, _gpu_checked
    with _gpu_lock:
        if _gpu_checked:
            return _gpu_cache
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_VideoController | Select-Object -First 1).Name"],
                capture_output=True, text=True, timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW)
            _gpu_cache = out.stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            _gpu_cache = None
        _gpu_checked = True
        return _gpu_cache


def node_info() -> dict:
    return {
        "name": platform.node(),
        "gpu": gpu_name(),
        "cores": os.cpu_count() or 1,
        "ram_gb": round(psutil.virtual_memory().total / 2**30),
        "cpu_percent": psutil.cpu_percent(interval=None),
        "app_version": config.APP_VERSION,
    }
