import asyncio
import sys
from pathlib import Path

import psutil
import pytest

from rman import config, render_script, renderer, win_job

FAKE = Path(renderer.__file__).parent / "dev" / "fake_blender.py"


def fake_argv(tmp_path, start, end, fail_at=None):
    argv = [sys.executable, str(FAKE), "--frames", str(start), str(end),
            "--outdir", str(tmp_path / "out"), "--delay", "0"]
    if fail_at is not None:
        argv += ["--fail-at", str(fail_at)]
    return argv


def test_build_args_order():
    args = renderer.build_args("C:/b/blender.exe", "C:/x/s.blend", "Scene", 1, 10)
    assert args == ["C:/b/blender.exe", "-b", "C:/x/s.blend",
                    "-S", "Scene",
                    "--python-expr", render_script.build_pre_script(),
                    "-s", "1", "-e", "10", "-a"]


def test_build_args_with_output_override():
    args = renderer.build_args("b.exe", "s.blend", None, 5, 6,
                               output_override="C:/out/frame_####")
    assert args == ["b.exe", "-b", "s.blend", "-o", "C:/out/frame_####",
                    "--python-expr", render_script.build_pre_script(),
                    "-s", "5", "-e", "6", "-a"]


def test_build_args_inserts_extra_args_before_a():
    args = renderer.build_args("b.exe", "s.blend", None, 1, 2,
                               extra_args=["--cycles-device", "OPTIX"])
    assert args == ["b.exe", "-b", "s.blend",
                    "--python-expr", render_script.build_pre_script(),
                    "--cycles-device", "OPTIX",
                    "-s", "1", "-e", "2", "-a"]


def test_build_args_empty_extra_args_same_as_none():
    # регрессия: пустой список и None дают ровно прежний argv. Сравнение с
    # ЛИТЕРАЛЬНЫМ списком, а не f(x) == f(x) — самосравнение прошло бы при
    # любой детерминированной реализации и не ловило бы ничего
    expected = ["b.exe", "-b", "s.blend", "-S", "Scene",
                "--python-expr", render_script.build_pre_script(),
                "-s", "1", "-e", "2", "-a"]
    assert renderer.build_args("b.exe", "s.blend", "Scene", 1, 2) == expected
    assert renderer.build_args("b.exe", "s.blend", "Scene", 1, 2,
                               extra_args=[]) == expected
    assert renderer.build_args("b.exe", "s.blend", "Scene", 1, 2,
                               extra_args=None) == expected


def test_no_overwrite_expr_sets_flags_for_all_scenes():
    s = render_script.build_pre_script()
    assert "use_overwrite = False" in s
    assert "use_placeholder = True" in s
    assert "bpy.data.scenes" in s


async def test_run_collects_events_and_exit_code(tmp_path):
    events = []
    proc = renderer.RenderProcess(fake_argv(tmp_path, 1, 3), tmp_path / "r.log")
    code = await proc.run(events.append)
    assert code == 0
    saved = [e for e in events if e["type"] == "saved"]
    assert len(saved) == 3
    assert (tmp_path / "r.log").read_text(encoding="utf-8").count("Saved:") == 3


async def test_run_reports_error_and_nonzero_exit(tmp_path):
    events = []
    proc = renderer.RenderProcess(fake_argv(tmp_path, 1, 5, fail_at=2), tmp_path / "r.log")
    code = await proc.run(events.append)
    assert code == 1
    assert any(e["type"] == "error" for e in events)
    assert len([e for e in events if e["type"] == "saved"]) == 1


async def test_kill_stops_process(tmp_path):
    import asyncio
    argv = [sys.executable, str(FAKE), "--frames", "1", "9999",
            "--outdir", str(tmp_path / "out"), "--delay", "0.2"]
    proc = renderer.RenderProcess(argv, tmp_path / "r.log")
    task = asyncio.create_task(proc.run(lambda e: None))
    await asyncio.sleep(0.5)
    proc.kill()
    # wait_for, а не голый await: без него промах kill означал бы ожидание
    # 9999 кадров по 0.2 с (~33 минуты) вместо честного падения теста
    code = await asyncio.wait_for(task, timeout=30)
    assert code != 0


class _FakeStdout:
    async def readline(self):
        return b""          # сразу EOF: читать нечего


class _FakeProc:
    """Подставной процесс: фиксирует, дошёл ли до него kill()."""

    def __init__(self):
        self.returncode = None
        self.killed = False
        # состояние на МОМЕНТ ожидания: просто `killed` проверять бесполезно —
        # run() зовёт kill() ещё и в finally, поэтому к концу он истинен всегда
        self.killed_when_waited = False
        self.stdout = _FakeStdout()
        self.pid = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        self.killed_when_waited = self.killed
        return self.returncode if self.returncode is not None else 0


async def test_kill_before_process_start_is_not_lost(tmp_path, monkeypatch):
    """Регрессия: kill() до создания процесса терялся молча.

    RenderProcess.kill() проверял `if self._proc and ...`, а между стартом
    корутины run() и возвратом create_subprocess_exec есть окно, в котором
    _proc ещё None. Запрошенная в этом окне остановка не доходила до Blender:
    рендер продолжал идти весь диапазон, хотя пользователь нажал «стоп».
    Тот же промах делал test_kill_stops_process флейковым — под нагрузкой
    Windows не всегда успевал создать процесс за отведённые 0.5 с, и набор
    вис на десятки минут.

    Процесс подставной СПЕЦИАЛЬНО: настоящий, убитый сразу после создания,
    оставляет недоформированный subprocess-транспорт, из-за чего следующий
    create_subprocess_exec в новом event loop зависает намертво (проверено —
    вешало весь файл). Здесь проверяется ровно логика защёлки, без ОС."""
    fake = _FakeProc()

    async def fake_exec(*args, **kwargs):
        return fake

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(win_job, "assign_pid", lambda *a, **kw: None)

    proc = renderer.RenderProcess([sys.executable, "-c", "pass"], tmp_path / "r.log")
    task = asyncio.create_task(proc.run(lambda e: None))
    proc.kill()                      # процесс заведомо ещё не создан
    assert proc._proc is None        # фиксируем, что окно реально поймано
    code = await asyncio.wait_for(task, timeout=10)
    assert fake.killed_when_waited, \
        "kill() до старта процесса потерялся — остановка не дошла до процесса"
    assert code != 0


async def test_run_kills_process_when_callback_raises(tmp_path):
    argv = [sys.executable, str(FAKE), "--frames", "1", "9999",
            "--outdir", str(tmp_path / "out"), "--delay", "0.2"]
    proc = renderer.RenderProcess(argv, tmp_path / "r.log")

    def boom(event):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await proc.run(boom)
    code = await asyncio.wait_for(proc._proc.wait(), timeout=5)
    assert code != 0


async def _spawn_sleeper(tmp_path, monkeypatch, low_priority: bool):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    s = config.load_settings()
    s["render_low_priority"] = low_priority
    config.save_settings(s)
    rp = renderer.RenderProcess(
        [sys.executable, "-c", "import time,sys; print('go', flush=True); time.sleep(30)"],
        tmp_path / "log.txt")
    task = asyncio.create_task(rp.run(lambda e: None))
    # дедлайн, а не голый спин: create_subprocess_exec на Windows/Py 3.14
    # изредка дедлочится навечно (py-spy: IocpProactor._poll, ребёнок застрял в
    # ранней инициализации) — без дедлайна этот цикл крутился бы бесконечно и
    # вешал весь набор. Пусть тест честно падает с понятным текстом.
    deadline = asyncio.get_running_loop().time() + 20
    while rp._proc is None:
        assert asyncio.get_running_loop().time() < deadline, (
            "create_subprocess_exec не вернулся за 20 с — известный "
            "перемежающийся дедлок asyncio subprocess (см. pytest.ini)")
        await asyncio.sleep(0.01)
    return rp, task


async def test_render_process_joins_job_and_lowers_priority(tmp_path, monkeypatch):
    rp, task = await _spawn_sleeper(tmp_path, monkeypatch, low_priority=True)
    try:
        assert win_job.is_pid_in_job(rp._proc.pid, win_job.render_job())
        assert psutil.Process(rp._proc.pid).nice() == psutil.BELOW_NORMAL_PRIORITY_CLASS
    finally:
        rp.kill()
        await task


async def test_render_process_normal_priority_when_disabled(tmp_path, monkeypatch):
    rp, task = await _spawn_sleeper(tmp_path, monkeypatch, low_priority=False)
    try:
        assert psutil.Process(rp._proc.pid).nice() == psutil.NORMAL_PRIORITY_CLASS
    finally:
        rp.kill()
        await task


async def test_log_is_appended_not_truncated(tmp_path):
    # один _run_job делает до MAX_RENDER_PASSES заходов на добор дыр — режим "w"
    # стирал лог предыдущего прохода, а повтор после ошибки стирал причину ошибки
    log = tmp_path / "job.log"
    for _ in range(2):
        proc = renderer.RenderProcess(fake_argv(tmp_path, 1, 2), log)
        await proc.run(lambda e: None)
    text = log.read_text(encoding="utf-8")
    assert text.count("===") == 2, "каждый проход добавляет свой заголовок"
    assert text.count("Saved:") == 4, "строки первого прохода не должны стираться"


async def test_log_rotates_when_too_big(tmp_path, monkeypatch):
    log = tmp_path / "job.log"
    monkeypatch.setattr(renderer, "LOG_MAX_BYTES", 10)
    log.write_text("x" * 50, encoding="utf-8")
    proc = renderer.RenderProcess(fake_argv(tmp_path, 1, 1), log)
    await proc.run(lambda e: None)
    assert log.with_name("job.log.1").read_text(encoding="utf-8") == "x" * 50
    assert "x" * 50 not in log.read_text(encoding="utf-8")
