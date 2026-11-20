from rman import config
from rman.net import identity


def test_node_id_generated_and_persisted(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    nid = identity.get_node_id()
    assert len(nid) == 32 and all(c in "0123456789abcdef" for c in nid)
    assert identity.get_node_id() == nid            # стабилен
    assert config.load_settings()["node_id"] == nid  # persisted


def test_node_id_differs_per_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path / "a"))
    a = identity.get_node_id()
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path / "b"))
    assert identity.get_node_id() != a


def test_protocol_constant():
    assert identity.PROTOCOL == 2
