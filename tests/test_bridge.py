import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from bridge import Bridge, BridgeError

TOKEN = "unit-test-secret"
ORIGIN = "chrome-extension://" + "a" * 32


@pytest.fixture
def bridge():
    b = Bridge(token=TOKEN, port=0)
    b.__enter__()
    yield b
    b.__exit__()


def request(b, path="/poll", token=TOKEN, origin=ORIGIN, data=None, host=None):
    headers = {"X-GIP-Token": token, "Origin": origin}
    if host:
        headers["Host"] = host
    req = urllib.request.Request(f"http://127.0.0.1:{b.port}{path}",
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers=headers)
    return urllib.request.urlopen(req, timeout=3)


def run_command(b, op, **kw):
    box = {}

    def target():
        try:
            box["result"] = b.command(op, **kw)
        except BridgeError as e:
            box["error"] = e
    t = threading.Thread(target=target)
    t.start()
    return t, box


def take_command(b):
    for _ in range(50):
        command = json.load(request(b))["command"]
        if command:
            return command
        time.sleep(0.02)
    raise AssertionError("no command")


def test_rejects_wrong_token_web_origin_and_host(bridge):
    for opts in ({"token": "wrong"}, {"origin": "https://example.com"}, {"host": "example.com"}):
        with pytest.raises(urllib.error.HTTPError) as e:
            request(bridge, **opts)
        assert e.value.code == 403


def test_only_paired_origin_can_poll(bridge):
    request(bridge).close()
    with pytest.raises(urllib.error.HTTPError) as e:
        request(bridge, origin="chrome-extension://" + "b" * 32)
    assert e.value.code == 403


def test_command_result_is_correlated_and_not_redelivered(bridge):
    t, box = run_command(bridge, "ping", timeout=2)
    command = take_command(bridge)
    assert command["op"] == "ping"
    assert json.load(request(bridge))["command"] is None
    request(bridge, "/result", data={"id": command["id"], "ok": True, "result": {"v": 1}}).close()
    t.join(3)
    assert box["result"] == {"v": 1}
    with pytest.raises(urllib.error.HTTPError) as e:
        request(bridge, "/result", data={"id": command["id"], "ok": True, "result": {}})
    assert e.value.code == 409


def test_extension_can_authenticate_when_browser_omits_origin(bridge):
    req = urllib.request.Request(f"http://127.0.0.1:{bridge.port}/poll",
                                 headers={"X-GIP-Token": TOKEN, "X-GIP-Origin": ORIGIN})
    with urllib.request.urlopen(req, timeout=3) as r:
        assert json.load(r)["command"] is None


def test_health(bridge):
    assert json.load(request(bridge, "/health"))["protocol"] == 1


def test_large_result_accepted(bridge):
    t, box = run_command(bridge, "fetchImage", timeout=5)
    command = take_command(bridge)
    big = "A" * 3_000_000
    request(bridge, "/result", data={"id": command["id"], "ok": True, "result": {"b64": big}}).close()
    t.join(5)
    assert len(box["result"]["b64"]) == 3_000_000


def test_connected_flag(bridge):
    assert not bridge.connected()
    request(bridge).close()
    assert bridge.connected()


def test_error_result_raises_with_code(bridge):
    t, box = run_command(bridge, "submit", timeout=2)
    command = take_command(bridge)
    request(bridge, "/result", data={"id": command["id"], "ok": False, "code": "LIMIT",
                                     "error": "try again in 2 hours"}).close()
    t.join(3)
    assert box["error"].code == "LIMIT"
    assert str(box["error"]) == "try again in 2 hours"


def test_late_result_after_timeout_is_409_and_next_command_ok(bridge):
    t, box = run_command(bridge, "status", timeout=0.3)
    command = take_command(bridge)
    t.join(2)
    assert box["error"].code == "TIMEOUT"
    with pytest.raises(urllib.error.HTTPError) as e:
        request(bridge, "/result", data={"id": command["id"], "ok": True, "result": {}})
    assert e.value.code == 409
    t2, box2 = run_command(bridge, "ping", timeout=2)
    c2 = take_command(bridge)
    request(bridge, "/result", data={"id": c2["id"], "ok": True, "result": "pong"}).close()
    t2.join(3)
    assert box2["result"] == "pong"


def test_cancel_all_unblocks_waiters(bridge):
    t, box = run_command(bridge, "submit", timeout=30)
    take_command(bridge)
    bridge.cancel_all()
    t.join(2)
    assert not t.is_alive()
    assert box["error"].code == "CANCELLED"
