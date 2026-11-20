import hashlib
import threading

import httpx
import pytest

from rman import release_updates as ru, updater

PAYLOAD = b"MZ" + b"x" * (1024 * 1024)


def release(tag="v0.9.9-beta", **fields):
    return {"tag_name": tag, "draft": False, "prerelease": "-" in tag, "body": "Changes",
            "assets": [{"name": "OctoRender.exe", "state": "uploaded", "size": len(PAYLOAD),
                        "digest": "sha256:" + hashlib.sha256(PAYLOAD).hexdigest(),
                        "browser_download_url": f"https://github.com/{ru.REPOSITORY}/releases/download/{tag}/OctoRender.exe"}], **fields}


def service(handler, *, settings=None, clock=None, idle=None, supported=None):
    return ru.ReleaseUpdates(current="0.9.8-beta", settings=lambda: settings or {},
        idle=idle or (lambda: True), supported=supported or (lambda: True), emit=lambda s: None,
        clock=clock or (lambda: 1000), startup_delay=60,
        client_factory=lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), **kw))


def test_version_selection_uses_numbers_channel_and_stable_precedence():
    releases = [release("v0.9.9"), release("v0.10.0-beta"), release("v1.0.0", draft=True),
                release("broken"), release("v0.9.0-beta")]
    assert ru.select_release(releases, "0.9.8-beta", True)["version"] == "0.10.0-beta"
    assert ru.select_release(releases, "0.9.8-beta", False)["version"] == "0.9.9"
    assert ru.select_release([release("v0.9.8")], "0.9.8-beta", True)["version"] == "0.9.8"
    assert ru.select_release([release("v0.9.8-beta")], "0.9.8", True) is None
    assert ru.version_key("0.9.8-beta.2") > ru.version_key("0.9.8-beta.1")


@pytest.mark.parametrize("field,value", [("digest", None), ("size", ru.MAX_BYTES + 1),
                                         ("browser_download_url", "https://evil.invalid/OctoRender.exe")])
def test_incomplete_or_untrusted_asset_rejected(field, value):
    r = release()
    r["assets"][0][field] = value
    with pytest.raises(updater.UpdateError):
        ru.select_release([r], "0.9.8-beta", True)


def test_checks_are_throttled_and_automatic_checks_wait_for_idle_and_setting():
    clock = [1000]
    settings = {"auto_check_updates": True}
    idle = [False]
    requests = []
    s = service(lambda r: requests.append(r) or httpx.Response(200, json=[]),
                settings=settings, clock=lambda: clock[0], idle=lambda: idle[0])
    assert not s.automatic_due()
    clock[0] += 61
    assert not s.automatic_due()
    idle[0] = True
    assert s.automatic_due()
    assert s.check()["status"] == "up_to_date"
    s.check()
    assert len(requests) == 1 and not s.automatic_due()
    clock[0] += ru.CHECK_INTERVAL
    assert s.automatic_due()
    settings["auto_check_updates"] = False
    assert not s.automatic_due()
    assert s.check()["status"] == "up_to_date"  # ручная проверка доступна
    assert len(requests) == 2


def test_rate_limit_defers_auto_retry_and_error_keeps_last_successful_time():
    clock = [1000]
    s = service(lambda r: httpx.Response(429, headers={"X-RateLimit-Reset": "10000"}), clock=lambda: clock[0])
    assert s.check()["status"] == "error"
    assert s.snapshot()["checked_at"] is None
    clock[0] = 5000
    assert not s.automatic_due()
    clock[0] = 10000
    assert s.automatic_due()


def test_simultaneous_checks_share_one_request():
    entered, finish = threading.Event(), threading.Event()
    calls = []

    def handler(request):
        calls.append(request)
        entered.set()
        assert finish.wait(3)
        return httpx.Response(200, json=[release()])

    s = service(handler)
    thread = threading.Thread(target=s.check)
    thread.start()
    try:
        assert entered.wait(3)
        assert s.check()["status"] == "checking"
    finally:
        finish.set()
        thread.join(3)
    assert len(calls) == 1 and s.snapshot()["status"] == "available"


def test_client_initialization_failure_does_not_disable_future_checks():
    clock = [1000]
    s = service(lambda r: httpx.Response(200, json=[]), clock=lambda: clock[0])
    original = s.client_factory

    def failed(**kwargs):
        raise OSError("certificate file unavailable")

    s.client_factory = failed
    assert s.check()["status"] == "error"
    s.client_factory = original
    clock[0] += ru.ERROR_INTERVAL
    assert s.automatic_due()
    assert s.check()["status"] == "up_to_date"


def test_verified_download_follows_github_cdn_and_keeps_private_metadata_out_of_ui():
    def handler(request):
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=[release()])
        if request.url.host == "github.com":
            return httpx.Response(302, headers={"Location": "https://release-assets.githubusercontent.com/asset"})
        return httpx.Response(200, content=PAYLOAD)

    s = service(handler)
    state = s.check()
    assert state["release"]["version"] == "0.9.9-beta"
    assert "url" not in state["release"] and "sha256" not in state["release"]
    payload, sha, version = s.download()
    assert payload == PAYLOAD and hashlib.sha256(payload).hexdigest() == sha and version == "0.9.9-beta"


@pytest.mark.parametrize("mode", ["truncated", "bad_hash", "too_large", "redirect"])
def test_failed_download_never_returns_installable_payload(mode):
    def handler(request):
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=[release()])
        if mode == "redirect":
            return httpx.Response(302, headers={"Location": "http://evil.invalid/OctoRender.exe"})
        body = PAYLOAD[:-1] if mode == "truncated" else b"MZ" + b"y" * (len(PAYLOAD)-2) if mode == "bad_hash" else PAYLOAD+b"x"
        return httpx.Response(200, content=body)

    s = service(handler)
    s.check()
    with pytest.raises(updater.UpdateError):
        s.download()
    assert s.snapshot()["status"] == "error"


def test_install_refuses_busy_node_and_changed_channel_before_network():
    calls = []
    idle = [True]
    settings = {"update_prereleases": True}
    s = service(lambda r: calls.append(r) or httpx.Response(200, json=[release()]),
                settings=settings, idle=lambda: idle[0])
    s.check()
    idle[0] = False
    with pytest.raises(updater.UpdateError, match="активные"):
        s.download()
    idle[0] = True
    settings["update_prereleases"] = False
    assert s.snapshot()["release"] is None
    with pytest.raises(updater.UpdateError, match="проверьте"):
        s.download()
    assert len(calls) == 1
