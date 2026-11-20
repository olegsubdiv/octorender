"""Запрет сна системы на время рендера (B1).

SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) держит систему
бодрой, пока идёт рендер: Windows иначе усыпляет машину посреди ночной
очереди. Дисплей гаснуть МОЖЕТ (ES_DISPLAY_REQUIRED не ставим) — рендеру
экран не нужен.

Флаг ES_CONTINUOUS привязан к ВЫЗЫВАЮЩЕМУ потоку и живёт, пока жив поток —
поэтому keep_awake должен звать один и тот же поток (у нас — поток event
loop, из run_loop). Смерть процесса снимает запрет автоматически.
"""
import ctypes

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.SetThreadExecutionState.restype = ctypes.c_uint32
_k32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]


def _set_state(flags: int) -> int:
    return _k32.SetThreadExecutionState(flags)


_awake = False


def keep_awake(on: bool) -> None:
    """Идемпотентно: повторный вызов в том же состоянии — no-op (run_loop
    зовёт с False на каждой холостой итерации). Возврат 0 из API — сбой:
    состояние не переключаем, следующий вызов попробует снова."""
    global _awake
    if on == _awake:
        return
    if _set_state(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)):
        _awake = on
