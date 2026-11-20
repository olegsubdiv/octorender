import io
import json
import zipfile

from rman import diag


def test_build_log_bundle_contains_logs_settings_node(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "app.log").write_bytes(b"line1\n")
    (tmp_path / "logs" / "app.log.1").write_text("old\n", encoding="utf-8")
    (tmp_path / "settings.json").write_text('{"port": 8720}', encoding="utf-8")
    data = diag.build_log_bundle(tmp_path, {"name": "PC1", "app_version": "x"})
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        assert {"logs/app.log", "logs/app.log.1", "settings.json", "node.json"} <= names
        meta = json.loads(z.read("node.json"))
        assert meta["name"] == "PC1" and "bundled_at" in meta
        assert z.read("logs/app.log") == b"line1\n"


def test_build_log_bundle_without_logs_dir(tmp_path):
    data = diag.build_log_bundle(tmp_path, {})
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.namelist() == ["node.json"]


def _inner(name: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("logs/app.log", f"log of {name}")
        z.writestr("node.json", "{}")
    return buf.getvalue()


def test_collect_bundles_folders_per_node_and_errors(tmp_path):
    targets = [{"node_id": "a1", "name": "Work PC", "peer": None},
               {"node_id": "b2", "name": "Render/Box", "peer": {"address": "x"}},
               {"node_id": "c3", "name": "Dead", "peer": {"address": "y"}}]

    def fetch(t):
        if t["node_id"] == "c3":
            raise RuntimeError("узел недоступен")
        return _inner(t["name"])

    path, results = diag.collect_bundles(tmp_path / "bundles", targets, fetch,
                                         now=1_700_000_000)
    assert path.parent == tmp_path / "bundles" and path.name.startswith("octorender-logs-")
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert "Work_PC/logs/app.log" in names
        assert "Render_Box/logs/app.log" in names   # слэш в имени не ломает путь
        assert "Dead/ERROR.txt" in names
        assert z.read("Dead/ERROR.txt").decode() == "узел недоступен"
    assert [r["ok"] for r in results] == [True, True, False]
    assert results[2]["error"] == "узел недоступен"


def test_collect_bundles_same_names_do_not_merge(tmp_path):
    targets = [{"node_id": "aaaaaaaa1", "name": "PC", "peer": None},
               {"node_id": "bbbbbbbb2", "name": "PC", "peer": None}]
    path, results = diag.collect_bundles(tmp_path, targets, lambda t: _inner(t["node_id"]))
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
    assert "PC/logs/app.log" in names and "PC-bbbbbbbb/logs/app.log" in names
