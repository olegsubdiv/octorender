import subprocess
import sys

from rman import win_job

SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


def test_child_dies_when_job_handle_closed():
    job = win_job.create_kill_on_close_job()
    proc = subprocess.Popen(SLEEPER, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        win_job.assign_pid(job, proc.pid)
        assert win_job.is_pid_in_job(proc.pid, job)
        win_job.close_handle(job)
        # ОС убивает участника при закрытии последнего handle job-объекта
        proc.wait(timeout=5)  # умер — не досыпает свои 60 с; код выхода не специфицируем
    finally:
        if proc.poll() is None:
            proc.kill()


def test_render_job_is_singleton():
    assert win_job.render_job() == win_job.render_job()


def test_assign_bad_pid_raises():
    import pytest
    job = win_job.create_kill_on_close_job()
    try:
        with pytest.raises(OSError):
            win_job.assign_pid(job, 4)  # SYSTEM-процесс: доступа нет
    finally:
        win_job.close_handle(job)
