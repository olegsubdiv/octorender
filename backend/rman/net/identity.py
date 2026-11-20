import uuid
import secrets

from .. import config

PROTOCOL = 2  # Менять только при несовместимости сетевого контракта.


def get_node_id() -> str:
    """Постоянный id узла; создаётся при первом обращении."""
    is_new = not config.settings_path().exists()
    settings = config.load_settings()
    if is_new:
        settings["farm_secret"] = secrets.token_urlsafe(32)
    nid = settings.get("node_id")
    if not nid:
        nid = uuid.uuid4().hex
        settings["node_id"] = nid
        config.save_settings(settings)
    return nid
