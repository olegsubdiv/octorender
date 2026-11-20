import json
import os
import platform
import random
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from . import applog, config, sysinfo, updater, win_job
from .applog import log
from .api import build_app, mount_frontend
from .net.discovery import Discovery
from .net.security import compatible_peers, accept_announcement, peer_compatible


def acquire_single_instance_lock(port: int) -> socket.socket | None:
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", port + 1))
        lock.listen(1)
        return lock
    except OSError:
        return None


def frontend_dist() -> Path:
    if getattr(sys, "frozen", False):  # PyInstaller
        return Path(sys._MEIPASS) / "frontend_dist"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[2] / "frontend" / "dist"


def asset_path(name: str) -> Path:
    # иконки и прочие ассеты: в сборке — рядом с датасами PyInstaller,
    # в dev — из assets/ в корне репо (тот же принцип, что frontend_dist)
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "assets" / name  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[2] / "assets" / name


# Проекция анонса, которая ложится в peers.status_json. render_on обязателен:
# без него тумблер рендера чужой машины в «Воркерах» всегда показывал бы «выкл»,
# и подтверждение оптимистичного переключения никогда бы не приходило.
PEER_STATUS_KEYS = ("status", "hw", "blenders", "work", "render_on", "protocol_version", "compatible",
                    "compatibility_reason", "authenticated", "auth_tag", "app_version")


def peer_status_json(payload: dict) -> str:
    return json.dumps({k: payload.get(k) for k in PEER_STATUS_KEYS},
                      ensure_ascii=False)


def _blend_paths_from_drop(event: dict) -> list[str]:
    """Пути .blend-файлов из drop-события pywebview (пути с полным
    диском есть только в Python-событии, JS File-объекты их не содержат)."""
    files = (event.get("dataTransfer") or {}).get("files") or []
    return [f["pywebviewFullPath"] for f in files
            if f.get("pywebviewFullPath")
            and str(f["pywebviewFullPath"]).lower().endswith(".blend")]


class JsApi:
    # ВАЖНО: только приватные атрибуты. pywebview рекурсивно обходит публичные
    # объектные атрибуты js_api и, дойдя до Window/.NET-объектов, способен
    # заблокировать UI-поток и event loop (зависание «Нет связи с сервисом»).
    def __init__(self):
        self._window = None

    def pick_files(self) -> list[str] | None:
        import webview
        result = self._window.create_file_dialog(
            webview.OPEN_DIALOG, allow_multiple=True,
            file_types=("Blender files (*.blend)", "All files (*.*)"))
        return list(result) if result else None

    def open_path(self, path: str) -> None:
        import os
        if path and Path(path).exists():
            os.startfile(path)

    def open_with(self, app: str, path: str) -> None:
        """B10 «Последний кадр» через settings.viewer_app. app и path — оба
        реальные файлы на диске: запускаем указанное приложение с путём
        аргументом. Если app пуст/не найден (дефолт настройки — ""), но сам
        path существует — фолбэк на open_path, чтобы кадр всё равно открылся
        системным ассоциированным приложением, а не пропал молча."""
        import os
        import subprocess
        if not path or not Path(path).exists():
            return
        if app and Path(app).exists():
            subprocess.Popen([app, path])
        else:
            os.startfile(path)


def main() -> None:
    import webview
    from PIL import Image, ImageDraw
    import pystray

    # kill-on-close job для всего дерева процессов: любой запущенный нами
    # Blender (анализ/упаковка/рендер) гибнет вместе с менеджером — включая
    # выход через os._exit из трея. Ставим до первого возможного subprocess.
    win_job.guard_process_tree()

    applog.setup(config.data_dir())
    settings = config.load_settings()
    applog.apply_level(bool(settings.get("debug_log")))
    updater.wait_for_predecessor()  # перезапуск после обновления exe
    updater.cleanup_old()  # хвосты прошлого обновления exe (.old/.new)
    log.info("запуск OctoRender %s, pid %s", config.APP_VERSION, os.getpid())
    port = int(settings.get("port", 8720))

    lock = acquire_single_instance_lock(port)
    if lock is None:
        # уже запущен (возможно, свёрнут в трей): просим первый экземпляр
        # показать окно — подключение к lock-порту служит сигналом (спека §6.2)
        try:
            socket.create_connection(("127.0.0.1", port + 1), timeout=2).close()
        except OSError:
            pass
        sys.exit(0)

    app = build_app()
    mount_frontend(app, frontend_dist())
    qm = app.state.qm
    # 0.0.0.0: межузловой HTTP этапа 2 — анонсы discovery приходят с LAN-адресов,
    # и пиры обращаются к API по ним (сеть доверенная, спека этапа 2 §1)
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port,
                                           log_level="warning",
                                           timeout_graceful_shutdown=3, proxy_headers=False))
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    def make_payload() -> dict:
        active = qm._active_job_id
        return {
            "name": platform.node(),
            "api_port": port,
            "status": "rendering" if active else "ready",
            "work": {"job_id": active, "frame": qm._current_frame} if active else None,
            "hw": sysinfo.node_info(),
            "blenders": [b["version"] for b in app.state.get_blenders()],
            "render_on": qm.render_on,
            "app_version": config.APP_VERSION,
        }

    last_seen_at: dict[str, float] = {}

    def on_announce(payload: dict, ip: str) -> None:
        # "peers"-события для UI шлёт node_ticker (api.py) — он опрашивает
        # qm.db.peers() каждые 2 с и потому ловит и оффлайн-переходы между
        # анонсами, не только сами анонсы; здесь только апсерт + sync-триггер
        if not config.load_settings().get("net_online", True):
            return  # локальный режим — чужие анонсы игнорируем
        node_id = payload["node_id"]
        now = time.time()
        existing = next((p for p in qm.db.peers() if p["node_id"] == node_id), None)
        if not accept_announcement(existing, payload, now):
            return
        prev = last_seen_at.get(node_id)
        last_seen_at[node_id] = now
        qm.db.upsert_peer(
            node_id, payload.get("name", ""), ip, payload.get("api_port", 8720),
            now, peer_status_json(payload))
        if not payload.get("compatible"):
            return
        if prev is None or now - prev > 30 or not existing or not peer_compatible(existing):
            log.debug("анонс %s (%s, %s): %s, sync",
                      payload.get("name"), node_id[:8], ip,
                      "новый" if prev is None else f"молчал {now - prev:.0f} с")
            peer = {"node_id": node_id, "address": ip,
                    "api_port": payload.get("api_port", 8720), "status_json": peer_status_json(payload)}
            threading.Thread(target=app.state.net.sync_with, args=(peer,),
                             daemon=True).start()

    discovery = Discovery(app.state.net.node_id, settings.get("udp_port", 8722),
                          make_payload, on_announce,
                          online=lambda: config.load_settings().get("net_online", True))
    discovery.start()

    # анти-энтропия: раз в минуту подтягиваем снапшот случайного свежего
    # пира — страхует от пропущенных broadcast-событий (потерянный UDP-пакет,
    # временный разрыв связи), не полагаясь только на события в реальном
    # времени. Поток демонический — останавливать явно не нужно, завершится
    # вместе с процессом.
    def anti_entropy_loop() -> None:
        while True:
            time.sleep(60)
            try:
                if not config.load_settings().get("net_online", True):
                    continue  # локальный режим — со снапшотами пиров не сверяемся
                fresh = [p for p in compatible_peers(qm.db.peers())
                        if p["last_seen"] > time.time() - 10]
                if fresh:
                    p = random.choice(fresh)
                    app.state.net.sync_with(
                        {"node_id": p["node_id"], "address": p["address"],
                         "api_port": p["api_port"], "status_json": p["status_json"]})
            except Exception:
                log.warning("анти-энтропийная сверка упала", exc_info=True)

    threading.Thread(target=anti_entropy_loop, daemon=True).start()

    js_api = JsApi()
    window = webview.create_window(
        "OctoRender", f"http://127.0.0.1:{port}", js_api=js_api,
        width=1280, height=800, min_size=(1100, 700),
        background_color="#0d0d12")
    js_api._window = window
    # ПОТОЛКА ширины окна НЕТ сознательно. Попытка ставить его через
    # window.events.shown + window.native.MaximumSize (коммит 1c652b1)
    # дедлочила запуск: pywebview в on_shown ЖДЁТ завершения обработчиков
    # на UI-потоке, а установка свойства WinForms-формы из потока обработчика
    # маршалится обратно в тот же UI-поток (py-spy стек 2026-07-24). Это то же
    # семейство дедлоков, что и публичный JsApi.window. Не повторять; при
    # реальной нужде — только BeginInvoke, и не из shown-обработчика.

    # повторный запуск exe подключается к lock-порту — показываем окно
    def lock_listener():
        while True:
            try:
                conn, _ = lock.accept()
            except OSError:
                return  # сокет закрыт при выходе
            conn.close()
            window.show()
            window.restore()

    threading.Thread(target=lock_listener, daemon=True).start()

    def make_icon() -> Image.Image:
        # осьминог OctoRender; фолбэк — старый рисованный значок, чтобы
        # отсутствие ассета не валило запуск трея
        try:
            return Image.open(asset_path("octorender-mini.png"))
        except OSError:
            img = Image.new("RGB", (64, 64), "#0d0d12")
            d = ImageDraw.Draw(img)
            d.rectangle([12, 20, 52, 44], outline="#7c6cf0", width=4)
            return img

    def on_show(icon, item):
        window.show()
        window.restore()

    def quit_app() -> None:
        # webview.start() может НЕ вернуться при живой WebView2-странице:
        # её teardown зависает (в логах "Failed to unregister class
        # Chrome_WidgetWin_0"), и процесс висит в памяти после «Выхода» —
        # его приходилось снимать через диспетчер задач. Поэтому не полагаемся
        # на возврат из start(): гасим иконку трея, убиваем активный рендер и
        # форсируем выход процесса. Job Object (kill-on-close) добивает Blender,
        # WebView2 сам закрывает свои дочерние процессы при смерти хоста
        # (проверено: сирот msedgewebview2 не остаётся). БД пишется синхронно
        # с commit на каждую операцию, терять при форс-выходе нечего.
        log.info("выход по запросу пользователя")
        try:
            tray.stop()
        except Exception:
            pass
        qm.stop()
        os._exit(0)

    def on_quit(icon, item):
        quit_app()

    def on_pause_render(icon, item):
        qm.set_render_on(False)

    def on_resume_render(icon, item):
        qm.set_render_on(True)

    tray = pystray.Icon("rman", make_icon(), "OctoRender", menu=pystray.Menu(
        pystray.MenuItem("Показать", on_show, default=True),
        pystray.MenuItem("Пауза рендера", on_pause_render),
        pystray.MenuItem("Продолжить", on_resume_render),
        pystray.MenuItem("Выход", on_quit)))
    threading.Thread(target=tray.run, daemon=True).start()

    # Запрос 2026-09-21: «Х» — честный выход (как «Выход» в трее), а в трей
    # уходит СВЕРНУТЬ. Раньше «Х» прятал окно, и пользователи считали, что
    # программа закрыта, хотя она продолжала рендерить/принимать задачи.
    def on_closing():
        quit_app()
        return False  # до сюда не дойдём — quit_app делает os._exit

    def on_minimized():
        # свернуть = в трей. hide() — НЕ из обработчика напрямую: обработчиков
        # events.* ждёт UI-поток, а hide маршалится в него же (инвариант 11,
        # семейство дедлоков MaximumSize/JsApi.window) — поэтому отдельный поток
        threading.Thread(target=window.hide, daemon=True).start()

    # drag&drop: полные пути файлов pywebview отдаёт только Python-обработчику,
    # зарегистрированному через его DOM API (сам захват путей в edgechromium
    # включается лишь при наличии такого drop-слушателя) — JS их не видит.
    dnd_wired = threading.Event()

    def on_loaded(*_args):
        if dnd_wired.is_set():
            return
        dnd_wired.set()
        from webview.dom import DOMEventHandler

        def on_drop(event):
            for p in _blend_paths_from_drop(event):
                if Path(p).exists():
                    qm.add_job(p)

        window.dom.body.events.dragover += DOMEventHandler(
            lambda e: None, prevent_default=True)
        window.dom.body.events.drop += DOMEventHandler(
            on_drop, prevent_default=True)

    window.events.loaded += on_loaded
    window.events.closing += on_closing
    window.events.minimized += on_minimized
    webview.start()
    try:
        tray.stop()  # no-op if already stopped via tray "Выход"
    except Exception:
        pass
    discovery.stop()
    # СНАЧАЛА убить активный рендер (спека §6.1): kill не должен зависеть от
    # graceful shutdown uvicorn — тот может ждать соединения дольше 10 с.
    qm.stop()
    server.should_exit = True
    server_thread.join(timeout=10)


if __name__ == "__main__":
    main()
