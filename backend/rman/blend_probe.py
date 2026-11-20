import json
import subprocess
from pathlib import Path

BEGIN = "RMAN_PROBE_BEGIN"
END = "RMAN_PROBE_END"
SCRIPT_PATH = Path(__file__).parent / "probe_script.py"


class ProbeError(Exception):
    def __init__(self, message: str, details: str = ""):
        super().__init__(message)
        self.details = details


def parse_probe_output(text: str) -> dict:
    start = text.find(BEGIN)
    end = text.find(END)
    if start == -1 or end == -1 or end < start:
        raise ProbeError("Не удалось проанализировать файл", details=text[-2000:])
    payload = text[start + len(BEGIN):end].strip()
    try:
        return json.loads(payload)
    except json.JSONDecodeError as e:
        raise ProbeError("Повреждённый ответ анализа", details=text[-2000:]) from e


def run_probe(blender_exe: str, blend_path: str, timeout: int = 120) -> dict:
    try:
        proc = subprocess.run(
            [blender_exe, "-b", blend_path, "--python", str(SCRIPT_PATH)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, text=True,
            encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        raise ProbeError("Анализ файла превысил таймаут", details=out[-2000:]) from e
    except OSError as e:
        raise ProbeError(f"Не удалось запустить Blender: {e}") from e
    return parse_probe_output(proc.stdout)
