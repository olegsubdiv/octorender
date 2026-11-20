import re

# Blender 5.x пишет логи с префиксом «MM:SS.mmm  категория | …»;
# после его срезания внутренний формат совпадает с 4.x (плюс пробел в «Fra: N»)
_PREFIX = re.compile(r"^\d+:\d+\.\d+\s+\S+\s+\|\s+")
_FRA = re.compile(r"^Fra:\s*(\d+)")
_SAMPLE = re.compile(r"Sample (\d+)/(\d+)")
_REMAINING = re.compile(r"Remaining:\s*([\d:.]+)")
_MEM = re.compile(r"Mem:\s*([\d.]+[KMG]?)")


def _clock_to_seconds(value: str) -> float | None:
    """«01:10.20» / «1:02:03.5» → секунды."""
    try:
        parts = value.split(":")
        seconds = 0.0
        for p in parts:
            seconds = seconds * 60 + float(p)
        return seconds
    except ValueError:
        return None
_SAVED = re.compile(r"^Saved: '(.+?)'")
# Маркеры нашего пре-скрипта (render_script): Blender 5.0.0 в логе рендера
# НЕ печатает «Fra: N» вовсе (лог с worker 2026-09-21: строки прогресса
# вида «render | Mem: 6509M | Rendered 0/4 Tiles, Sample 1/128»), а 5.1.2 —
# печатает. Чтобы не зависеть от формата, обработчики render_pre/render_write
# печатают свои строки — они первичны, «Fra:»/«Saved:» остаются фолбэком.
_RMAN_FRAME = re.compile(r"^RMAN_FRAME (\d+)")
_RMAN_SAVED = re.compile(r"^RMAN_SAVED '(.+?)'$")
_SKIP = re.compile(r'^skipping existing frame "(.+)"', re.IGNORECASE)
_SKIP_NUM = re.compile(r"(\d+)(?:\.[^.\\/]+)?$")


def parse_line(line: str) -> dict | None:
    line = _PREFIX.sub("", line, count=1)
    m = _RMAN_FRAME.match(line)
    if m:
        return {"type": "frame", "frame": int(m.group(1))}
    m = _RMAN_SAVED.match(line)
    if m:
        return {"type": "saved", "path": m.group(1)}
    m = _SAVED.match(line)
    if m:
        return {"type": "saved", "path": m.group(1)}
    m = _SKIP.match(line)
    if m:
        path = m.group(1)
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        num = _SKIP_NUM.search(name)
        return {"type": "skipped", "path": path,
                "frame": int(num.group(1)) if num else None}
    m = _FRA.match(line)
    if m:
        frame = int(m.group(1))
        s = _SAMPLE.search(line)
        if s:
            rem = _REMAINING.search(line)
            mem = _MEM.search(line)
            return {"type": "progress", "frame": frame,
                    "sample": int(s.group(1)), "total": int(s.group(2)),
                    "remaining_s": _clock_to_seconds(rem.group(1)) if rem else None,
                    "mem": mem.group(1) if mem else None}
        return {"type": "frame", "frame": frame}
    s = _SAMPLE.search(line)
    if s and ("Rendered" in line or "Remaining:" in line or "Mem:" in line):
        # Blender 5.0.0: строка прогресса без «Fra:» — кадр неизвестен (None),
        # queue_manager подставит текущий (из RMAN_FRAME). Гейт по соседним
        # полям, чтобы голое «Sample 10/64» из посторонних сообщений не
        # считалось прогрессом (test_bare_sample_line_without_fra_is_none).
        rem = _REMAINING.search(line)
        mem = _MEM.search(line)
        return {"type": "progress", "frame": None,
                "sample": int(s.group(1)), "total": int(s.group(2)),
                "remaining_s": _clock_to_seconds(rem.group(1)) if rem else None,
                "mem": mem.group(1) if mem else None}
    if line.startswith("Error:"):
        return {"type": "error", "message": line[len("Error:"):].strip()}
    return None
