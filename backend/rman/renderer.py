import asyncio
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import config, render_script, win_job
from .render_parse import parse_line

# лог задачи копится по проходам (append), поэтому нужен предел: при превышении
# уезжает в .log.1, заменяя предыдущий архив. Двух файлов достаточно — лог нужен
# для разбора последнего сбоя, а не как история за всё время.
LOG_MAX_BYTES = 20 * 1024 * 1024


def rotate_log(log_path: Path) -> None:
    try:
        if log_path.exists() and log_path.stat().st_size > LOG_MAX_BYTES:
            os.replace(log_path, log_path.with_name(log_path.name + ".1"))
    except OSError:
        pass  # ротация — удобство, а не условие запуска рендера

_EXT_BY_FORMAT = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "OPEN_EXR": ".exr",
    "OPEN_EXR_MULTILAYER": ".exr",
    "TIFF": ".tif",
    "TARGA": ".tga",
    "BMP": ".bmp",
    "WEBP": ".webp",
}


def ext_for_format(file_format: str | None) -> str:
    """Расширение файла кадра по формату вывода сцены Blender (спека §7);
    неизвестный/отсутствующий формат — .png (наиболее частый случай)."""
    return _EXT_BY_FORMAT.get(file_format or "", ".png")


def build_args(blender_exe: str, blend_path: str, scene: str | None,
               start: int, end: int, output_override: str | None = None,
               pre_script: str | None = None,
               extra_args: list[str] | None = None,
               device_script: str = "") -> list[str]:
    args = [blender_exe, "-b", blend_path]
    if scene:
        args += ["-S", scene]
    if output_override:
        args += ["-o", output_override]
    if pre_script is None:
        pre_script = render_script.build_pre_script()
    args += ["--python-expr", pre_script]
    # B7: пользовательские аргументы идут ПОСЛЕ служебного пре-скрипта и ДО
    # -s/-e/-a — диапазон и запуск анимации остаются последними
    if extra_args:
        args += list(extra_args)
    if device_script:
        # Учитываем движок после локальных extra_args. Blender должен
        # прервать запуск, если явно выбранное устройство недоступно.
        args += ["--python-exit-code", "23", "--python-expr", device_script]
    args += ["-s", str(start), "-e", str(end), "-a"]
    return args


class RenderProcess:
    def __init__(self, argv: list[str], log_path: Path):
        self.argv = argv
        self.log_path = log_path
        self._proc: asyncio.subprocess.Process | None = None
        # защёлка остановки: между стартом run() и возвратом
        # create_subprocess_exec есть окно, в котором _proc ещё None. Без
        # защёлки запрошенный в этом окне kill() терялся молча — Blender
        # доводил весь диапазон до конца, хотя пользователь нажал «стоп»
        self._kill_requested = False

    async def run(self, on_event: Callable[[dict], None]) -> int:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        rotate_log(self.log_path)
        flags = subprocess.CREATE_NO_WINDOW
        if config.load_settings().get("render_low_priority", True):
            flags |= win_job.BELOW_NORMAL_PRIORITY_CLASS
        self._proc = await asyncio.create_subprocess_exec(
            *self.argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            creationflags=flags)
        if self._kill_requested:
            # остановку попросили, пока процесс ещё создавался — исполняем её
            # сразу, иначе она была бы потеряна навсегда
            self._proc.kill()
        try:
            win_job.assign_pid(win_job.render_job(), self._proc.pid)
        except OSError:
            pass  # без job object рендер всё равно идёт — гарантия деградирует, не падаем
        if self._proc.stdout is None:
            raise RuntimeError("subprocess stdout pipe missing")
        try:
            # append, а НЕ "w": один _run_job делает до MAX_RENDER_PASSES заходов
            # на добор дыр, и режим перезаписи стирал лог предыдущего прохода;
            # повтор после ошибки стирал лог с причиной этой ошибки
            with open(self.log_path, "a", encoding="utf-8", errors="replace") as log:
                log.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} "
                          f"{' '.join(self.argv)}\n")
                log.flush()
                while True:
                    raw = await self._proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    log.write(line + "\n")
                    log.flush()
                    event = parse_line(line)
                    if event:
                        on_event(event)
            return await self._proc.wait()
        finally:
            self.kill()

    def kill(self) -> None:
        # флаг ставится ДО проверки: если процесса ещё нет, run() исполнит
        # остановку сразу после create_subprocess_exec
        self._kill_requested = True
        if self._proc and self._proc.returncode is None:
            self._proc.kill()
