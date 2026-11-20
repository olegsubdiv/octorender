"""Токены пути вывода (спека B6): пользователь пишет в output_override
шаблон с токенами {blend} {scene} {view_layer} {camera} {engine};
раскрытие — ТОЛЬКО у владельца (queue_manager._analyze_job_slotted/
edit_job/create_variants), результат едет в реплицируемой колонке
output_resolved. Воркер сам ничего не раскрывает — получает готовый путь
репликацией (правило проекта: данные реплицируются, код — никогда, здесь
же речь о данных, но раскрывающая функция должна остаться источником
правды в одном месте — у владельца).
"""
import re
from pathlib import Path

TOKENS = ("{blend}", "{scene}", "{view_layer}", "{camera}", "{engine}")
_KNOWN = re.compile(r"\{(blend|scene|view_layer|camera|engine)\}")


def has_tokens(template: str) -> bool:
    return bool(template) and bool(_KNOWN.search(template))


def resolve(template: str, job_row: dict) -> str:
    """Только известные токены; {xxx} неизвестный остаётся литералом.
    None-поля -> пустая строка. Раскрытие ТОЛЬКО у владельца."""
    vals = {
        "blend": Path(job_row.get("blend_path") or "").stem,
        "scene": job_row.get("scene") or "",
        "view_layer": job_row.get("view_layer") or "",
        "camera": job_row.get("camera") or "",
        "engine": (job_row.get("engine") or "").lower(),
    }
    return _KNOWN.sub(lambda m: vals[m.group(1)], template)
