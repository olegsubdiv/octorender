"""Диагностика (спека 2026-09-21): бандл логов узла и сбор бандлов с машин.

Зачем: «непонятное поведение на одном из ПК» разбирается по логам, а ходить
к каждой машине руками неудобно. Узел отдаёт zip своих логов по
`GET /api/net/logs`, а рабочая машина складывает бандлы выбранных узлов в
один архив `<data_dir>/log-bundles/octorender-logs-<штамп>.zip` — папка на
машину. Логи Blender-рендеров сознательно не включаются: они большие, а
разбираем поведение менеджера.
"""

import io
import json
import re
import time
import zipfile
from pathlib import Path
from typing import Callable

from .applog import log


def build_log_bundle(data_dir: Path, node_meta: dict) -> bytes:
    """zip в памяти: logs/* (app.log + ротации), settings.json, node.json.
    Файлы читаются целиком — они ограничены RotatingFileHandler (5 МБ × 4)."""
    for h in log.handlers:
        try:
            h.flush()  # хвост лога должен попасть в бандл, а не остаться в буфере
        except Exception:
            pass
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        logs = Path(data_dir) / "logs"
        if logs.is_dir():
            for p in sorted(logs.iterdir()):
                if p.is_file():
                    try:
                        z.writestr(f"logs/{p.name}", p.read_bytes())
                    except OSError as e:
                        z.writestr(f"logs/{p.name}.ERROR.txt", str(e))
        settings = Path(data_dir) / "settings.json"
        if settings.is_file():
            try:
                safe_settings = json.loads(settings.read_text(encoding="utf-8"))
                safe_settings.pop("farm_secret", None)
                z.writestr("settings.json", json.dumps(safe_settings, ensure_ascii=False, indent=2))
            except (OSError, ValueError, TypeError) as e:
                z.writestr("settings.json.ERROR.txt", str(e))
        z.writestr("node.json", json.dumps(
            {**node_meta, "bundled_at": time.time()}, ensure_ascii=False, indent=2))
    return buf.getvalue()


def _safe_name(name: str) -> str:
    # имя машины идёт в путь внутри zip — режем всё, кроме букв/цифр/./-/_
    return re.sub(r"[^\w.\-]+", "_", name or "node", flags=re.UNICODE) or "node"


def collect_bundles(out_dir: Path, targets: list[dict],
                    fetch: Callable[[dict], bytes],
                    now: float | None = None) -> tuple[Path, list[dict]]:
    """Собирает бандлы узлов в один zip. `targets` — [{node_id, name,
    peer | None}]: peer=None — эта машина (fetch зовётся с target как есть,
    вызывающий сам различает). Ошибка одного узла не роняет сбор: в архиве
    появляется `<имя>/ERROR.txt`, а в результатах — ok=False с текстом."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"octorender-logs-{stamp}.zip"
    results: list[dict] = []
    used: set[str] = set()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for t in targets:
            folder = _safe_name(t.get("name") or t["node_id"])
            if folder in used:  # две машины с одним именем — не склеиваем
                folder = f"{folder}-{t['node_id'][:8]}"
            used.add(folder)
            try:
                data = fetch(t)
                with zipfile.ZipFile(io.BytesIO(data)) as inner:
                    for info in inner.infolist():
                        if info.is_dir():
                            continue
                        out.writestr(f"{folder}/{info.filename}", inner.read(info))
                results.append({"node_id": t["node_id"], "name": t.get("name"),
                                "ok": True, "error": None})
            except Exception as e:
                msg = str(e) or e.__class__.__name__
                out.writestr(f"{folder}/ERROR.txt", msg)
                results.append({"node_id": t["node_id"], "name": t.get("name"),
                                "ok": False, "error": msg})
    return path, results
