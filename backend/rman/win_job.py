"""Windows Job Object: рендер-процессы умирают вместе с менеджером.

Job с флагом KILL_ON_JOB_CLOSE убивает всех участников, когда закрывается
последний handle — в т.ч. когда ОС закрывает handle при смерти процесса
менеджера (крэш, kill из диспетчера, таймаут выключения).
"""
import ctypes
import os
from ctypes import wintypes

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
# спека 2026-09-21: разрешить ЯВНЫЙ breakaway (CREATE_BREAKAWAY_FROM_JOB) —
# нужен помощнику перезапуска после обновления exe (updater.spawn_relauncher).
# Дочерние Blender'ы флаг не передают и остаются в job как раньше.
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateJobObjectW.restype = wintypes.HANDLE
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                         ctypes.c_void_p, wintypes.DWORD]
_k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                ctypes.POINTER(wintypes.BOOL)]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
                ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def create_kill_on_close_job() -> int:
    handle = _k32.CreateJobObjectW(None, None)
    if not handle:
        raise OSError(ctypes.get_last_error(), "CreateJobObjectW")
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK)
    if not _k32.SetInformationJobObject(handle, JobObjectExtendedLimitInformation,
                                        ctypes.byref(info), ctypes.sizeof(info)):
        err = ctypes.get_last_error()
        _k32.CloseHandle(handle)
        raise OSError(err, "SetInformationJobObject")
    return handle


def assign_pid(job_handle: int, pid: int) -> None:
    proc = _k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
    if not proc:
        raise OSError(ctypes.get_last_error(), f"OpenProcess({pid})")
    try:
        if not _k32.AssignProcessToJobObject(job_handle, proc):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject")
    finally:
        _k32.CloseHandle(proc)


def is_pid_in_job(pid: int, job_handle: int) -> bool:
    proc = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not proc:
        raise OSError(ctypes.get_last_error(), f"OpenProcess({pid})")
    try:
        result = wintypes.BOOL(False)
        if not _k32.IsProcessInJob(proc, job_handle, ctypes.byref(result)):
            raise OSError(ctypes.get_last_error(), "IsProcessInJob")
        return bool(result.value)
    finally:
        _k32.CloseHandle(proc)


def close_handle(handle: int) -> None:
    _k32.CloseHandle(handle)


_render_job: int | None = None


def render_job() -> int:
    global _render_job
    if _render_job is None:
        _render_job = create_kill_on_close_job()
    return _render_job


_app_job: int | None = None


def guard_process_tree() -> None:
    """Помещает ТЕКУЩИЙ процесс в kill-on-close job: все дочерние Blender'ы
    (probe/pack/render) гибнут вместе с менеджером — при обычном выходе, при
    os._exit из трея, крэше или снятии из диспетчера. Без этого субпроцессы
    анализа (blend_probe/blend_pack идут через subprocess.run, НЕ через
    render_job) осиротели бы: их таймаут живёт в Python-процессе, а os._exit
    убивает его мгновенно — Blender повисает навсегда и забивает машину.
    Дочерние процессы наследуют членство в job автоматически. Идемпотентно,
    best-effort: если процесс уже в неразрываемом job, деградируем тихо."""
    global _app_job
    if _app_job is not None:
        return
    try:
        job = create_kill_on_close_job()
        assign_pid(job, os.getpid())  # назначаем сам процесс
        _app_job = job  # держим handle живым весь процесс — иначе job закроется
    except OSError:
        pass
