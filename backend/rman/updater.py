"""Обновление exe по сети (спека 2026-09-21).

Приёмник (`POST /api/net/update`) получает байты нового OctoRender.exe,
кладёт их рядом с текущим как `.new.exe`, сверяет sha256, переименовывает
текущий exe в `.old.exe` (запущенный exe нельзя перезаписать, но МОЖНО
переименовать), новый — на место текущего, запускает помощника вне Job
Object, который дождётся выхода процесса и запустит exe заново, и гасит
процесс как «Выход» из трея. Файл пишет наш процесс, а не браузер, поэтому
Mark-of-the-Web (и окно SmartScreen «Windows защитила ваш компьютер») не
появляется — проверяется приёмкой.

Все шаги, трогающие ФС и процессы, вынесены в функции с инжекцией путей,
чтобы тестироваться на tmp_path без реального exe.
"""

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

from .applog import log

# CREATE_BREAKAWAY_FROM_JOB: помощник должен пережить закрытие kill-on-close
# job (win_job.guard_process_tree) — иначе умрёт вместе с нами, не успев
# перезапустить exe. Job для этого создаётся с JOB_OBJECT_LIMIT_BREAKAWAY_OK.
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200


class UpdateError(Exception):
    pass


def exe_path() -> Path | None:
    """Путь текущего exe — только во frozen-сборке; в dev обновлять нечего."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return None


def is_onefile() -> bool:
    """Onefile-сборка распаковывается во временную папку (_MEIPASS вне папки
    exe); у onedir `_MEIPASS` — это `<папка exe>/_internal`. Рассылать по сети
    можно ТОЛЬКО onefile: один exe самодостаточен, а exe из onedir без
    `_internal` на приёмнике не запустится."""
    exe = exe_path()
    mei = getattr(sys, "_MEIPASS", None)
    if exe is None or not mei:
        return False
    try:
        return Path(mei).resolve().parent != exe.parent
    except OSError:
        return False


def old_path(exe: Path) -> Path:
    return exe.with_name(exe.stem + ".old.exe")


def new_path(exe: Path) -> Path:
    return exe.with_name(exe.stem + ".new.exe")


def stage_and_swap(exe: Path, payload: bytes, sha256: str) -> None:
    """Записать payload как .new.exe, сверить хэш, подменить exe.
    При несовпадении хэша ничего не трогается, кроме удаления .new."""
    if hashlib.sha256(payload).hexdigest().lower() != sha256.lower():
        raise UpdateError("sha256 не совпадает — файл повреждён при передаче")
    if len(payload) < 1024 * 1024:
        # OctoRender.exe — десятки МБ; «exe» меньше мегабайта — точно не он
        raise UpdateError("файл слишком мал для OctoRender.exe")
    if payload[:2] != b"MZ":
        raise UpdateError("файл не является исполняемым (нет MZ-заголовка)")
    new = new_path(exe)
    old = old_path(exe)
    try:
        new.write_bytes(payload)
    except OSError as e:
        raise UpdateError(f"не удалось записать новый exe: {e}") from e
    try:
        old.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        os.replace(exe, old)
    except OSError as e:
        new.unlink(missing_ok=True)
        raise UpdateError(f"не удалось отложить текущий exe: {e}") from e
    try:
        os.replace(new, exe)
    except OSError as e:
        # откат: вернуть старый на место, чтобы машина не осталась без exe
        try:
            os.replace(old, exe)
        except OSError:
            pass
        new.unlink(missing_ok=True)
        raise UpdateError(f"не удалось поставить новый exe: {e}") from e


# Переменная, с которой перезапускается новый exe: «дождись выхода этого pid
# и только потом стартуй» (main.wait_for_predecessor). Раньше помощником был
# powershell (Wait-Process; Start-Process) — в onefile-сборке он не
# появлялся вовсе (2026-09-21, воспроизведено на смоук-экземпляре: ни одного
# процесса с Wait-Process за 12 с, при том что Popen не бросал). Запуск
# самого exe проще и наблюдаем: новый экземпляр пишет «запуск» в app.log.
WAIT_PID_ENV = "RMAN_WAIT_FOR_PID"


def spawn_relauncher(exe: Path, pid: int | None = None) -> subprocess.Popen:
    pid = os.getpid() if pid is None else pid
    # Onefile-бутлоадер PyInstaller передаёт ребёнку _MEIPASS2/_PYI_* — с ними
    # новый exe НЕ распаковывает себя, а берёт временную папку СТАРОГО
    # процесса, которую тот удаляет при выходе → «No module named
    # _cffi_backend» (2026-09-21, воспроизведено). Вычищаем.
    env = {k: v for k, v in os.environ.items()
           if k != "_MEIPASS2" and not k.startswith("_PYI_")}
    # ждём и питон-процесс, и его бутлоадер-родителя: тот держит exe/.old.exe
    # открытым ещё несколько секунд после выхода ребёнка (cleanup_old падал
    # на «Access is denied»)
    env[WAIT_PID_ENV] = ",".join(str(p) for p in (pid, os.getppid()))
    proc = subprocess.Popen(
        [str(exe)], cwd=str(exe.parent), env=env,
        creationflags=(CREATE_BREAKAWAY_FROM_JOB | DETACHED_PROCESS
                       | CREATE_NEW_PROCESS_GROUP),
        close_fds=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log.info("помощник перезапуска запущен: pid %s (ждёт выхода %s)", proc.pid, pid)
    return proc


def wait_for_predecessor(timeout_s: float = 60.0) -> None:
    """Вызывается из main() ДО захвата single-instance lock: если нас запустил
    spawn_relauncher, ждём, пока старый процесс (держатель lock-порта)
    выйдет. Переменную снимаем, чтобы её не унаследовали Blender'ы."""
    raw = os.environ.pop(WAIT_PID_ENV, None)
    if not raw:
        return
    try:
        pids = [int(p) for p in raw.split(",") if p.strip()]
    except ValueError:
        return
    import psutil
    deadline = time.monotonic() + timeout_s
    alive = lambda: [p for p in pids if psutil.pid_exists(p)]  # noqa: E731
    while alive() and time.monotonic() < deadline:
        time.sleep(0.2)
    log.info("предшественники %s %s, стартуем", pids,
             "вышли" if not alive() else f"не вышли за таймаут: {alive()}")


def cleanup_old(exe: Path | None = None) -> None:
    """При старте: убрать .old.exe/.new.exe прошлого обновления. Best-effort."""
    exe = exe or exe_path()
    if exe is None:
        return
    for p in (old_path(exe), new_path(exe)):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            log.warning("не удалось удалить %s", p, exc_info=True)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
