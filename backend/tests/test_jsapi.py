import json

from rman.main import JsApi, _blend_paths_from_drop


def test_jsapi_exposes_no_public_object_attributes():
    """pywebview рекурсивно обходит публичные объектные атрибуты js_api
    (generate_js_object): публичная ссылка на Window утаскивает обход в граф
    WinForms/.NET и способна намертво заблокировать UI-поток и event loop.
    Инвариант: у JsApi нет публичных не-вызываемых атрибутов."""
    api = JsApi()
    leaked = [n for n in dir(api)
              if not n.startswith("_") and not callable(getattr(api, n))]
    assert leaked == []


def test_blend_paths_from_drop_filters_by_path_and_extension():
    event = {"dataTransfer": {"files": [
        {"name": "a.blend", "pywebviewFullPath": "C:/x/a.blend"},
        {"name": "b.BLEND", "pywebviewFullPath": "C:/x/b.BLEND"},
        {"name": "c.txt", "pywebviewFullPath": "C:/x/c.txt"},
        {"name": "d.blend"},  # без pywebviewFullPath (браузерный drop)
    ]}}
    assert _blend_paths_from_drop(event) == ["C:/x/a.blend", "C:/x/b.BLEND"]


def test_blend_paths_from_drop_tolerates_missing_fields():
    assert _blend_paths_from_drop({}) == []
    assert _blend_paths_from_drop({"dataTransfer": {}}) == []
    assert _blend_paths_from_drop({"dataTransfer": {"files": []}}) == []


def test_peer_status_json_keeps_render_on():
    from rman.main import peer_status_json
    payload = {"status": "ready", "hw": {}, "blenders": [], "work": None,
               "render_on": True, "node_id": "X", "name": "PC"}
    out = json.loads(peer_status_json(payload))
    # без render_on тумблер воркера врал бы всегда
    assert out["render_on"] is True
    assert set(out) == {"status", "hw", "blenders", "work", "render_on", "protocol_version",
                        "compatible", "compatibility_reason", "authenticated", "auth_tag", "app_version"}


def test_single_instance_lock_and_wakeup_signal():
    import socket

    from rman.main import acquire_single_instance_lock

    port = 18790  # lock живёт на port+1
    lock = acquire_single_instance_lock(port)
    assert lock is not None
    try:
        # второй экземпляр не получает lock…
        assert acquire_single_instance_lock(port) is None
        # …но может подключиться как сигнал «покажи окно»
        client = socket.create_connection(("127.0.0.1", port + 1), timeout=2)
        conn, _ = lock.accept()
        conn.close()
        client.close()
    finally:
        lock.close()


def test_open_with_launches_app_when_both_app_and_path_exist(tmp_path, monkeypatch):
    # B10 «Последний кадр»: заданный settings.viewer_app — Popen([app, path])
    app_exe = tmp_path / "viewer.exe"
    app_exe.write_bytes(b"")
    target = tmp_path / "frame.png"
    target.write_bytes(b"")
    popen_calls = []
    startfile_calls = []
    monkeypatch.setattr("subprocess.Popen", lambda argv: popen_calls.append(argv))
    monkeypatch.setattr("os.startfile", lambda p: startfile_calls.append(p), raising=False)

    JsApi().open_with(str(app_exe), str(target))

    assert popen_calls == [[str(app_exe), str(target)]]
    assert startfile_calls == []


def test_open_with_falls_back_to_startfile_when_app_is_empty(tmp_path, monkeypatch):
    # viewer_app == "" (дефолт настройки) — молчаливого отказа быть не должно,
    # открываем системным ассоциированным приложением, как open_path
    target = tmp_path / "frame.png"
    target.write_bytes(b"")
    popen_calls = []
    startfile_calls = []
    monkeypatch.setattr("subprocess.Popen", lambda argv: popen_calls.append(argv))
    monkeypatch.setattr("os.startfile", lambda p: startfile_calls.append(p), raising=False)

    JsApi().open_with("", str(target))

    assert popen_calls == []
    assert startfile_calls == [str(target)]


def test_open_with_falls_back_to_startfile_when_app_does_not_exist(tmp_path, monkeypatch):
    target = tmp_path / "frame.png"
    target.write_bytes(b"")
    popen_calls = []
    startfile_calls = []
    monkeypatch.setattr("subprocess.Popen", lambda argv: popen_calls.append(argv))
    monkeypatch.setattr("os.startfile", lambda p: startfile_calls.append(p), raising=False)

    JsApi().open_with(str(tmp_path / "no_such_viewer.exe"), str(target))

    assert popen_calls == []
    assert startfile_calls == [str(target)]


def test_open_with_does_nothing_when_path_does_not_exist(tmp_path, monkeypatch):
    # ни app, ни системный фолбэк не запускаются на несуществующий файл кадра —
    # тот же инвариант, что у open_path
    popen_calls = []
    startfile_calls = []
    monkeypatch.setattr("subprocess.Popen", lambda argv: popen_calls.append(argv))
    monkeypatch.setattr("os.startfile", lambda p: startfile_calls.append(p), raising=False)

    JsApi().open_with(str(tmp_path / "viewer.exe"), str(tmp_path / "no_such.png"))

    assert popen_calls == []
    assert startfile_calls == []
