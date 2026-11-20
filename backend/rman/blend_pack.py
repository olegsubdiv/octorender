import json
import subprocess
from pathlib import Path

BEGIN = "RMAN_PACK_BEGIN"
END = "RMAN_PACK_END"
SCRIPT_PATH = Path(__file__).parent / "pack_script.py"


class PackError(Exception):
    def __init__(self, message: str, details: str = ""):
        super().__init__(message)
        self.details = details


def parse_pack_output(text: str) -> None:
    start = text.find(BEGIN)
    end = text.find(END)
    if start == -1 or end == -1 or end < start:
        raise PackError("Не удалось упаковать ресурсы", details=text[-2000:])
    payload = text[start + len(BEGIN):end].strip()
    try:
        json.loads(payload)
    except json.JSONDecodeError as e:
        raise PackError("Повреждённый ответ упаковки", details=text[-2000:]) from e


def run_pack(blender_exe: str, blend_path: str, out_path: str,
             timeout: int = 300) -> None:
    """Упаковывает ресурсы blend-файла в копию out_path. Таймаут больше,
    чем у probe: сохранение крупного упакованного файла — это запись
    сотен мегабайт, а не чтение метаданных."""
    try:
        proc = subprocess.run(
            [blender_exe, "-b", blend_path, "--python", str(SCRIPT_PATH),
             "--", out_path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, text=True,
            encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        raise PackError("Упаковка превысила таймаут", details=out[-2000:]) from e
    except OSError as e:
        raise PackError(f"Не удалось запустить Blender: {e}") from e
    parse_pack_output(proc.stdout)
    if not Path(out_path).is_file():
        raise PackError("Упаковка не создала файл копии",
                        details=proc.stdout[-2000:])
