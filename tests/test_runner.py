import io
import queue

import pytest
from PIL import Image

import runner as runner_mod
from bridge import BridgeError
from jobs import QueueRow
from profiles import Profile
from runner import Runner
from store import Store


def png_b64():
    import base64
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "blue").save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


PNG = png_b64()


def section(tag, base="無", cast="無"):
    return (f"### {tag}\n- 出場人物：{cast}\n- 底圖：{base}\n- 已處理：\n\n"
            f"```prompt\nprompt for {tag}\n```\n\n")


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeBridge:
    """依腳本回應指令。status_script: tag -> list of status dicts（最後一個重複）。"""

    def __init__(self, clock, status_script=None, submit_errors=None, runner_ref=None):
        self.clock = clock
        self.calls = []
        self.status_script = status_script or {}
        self.submit_errors = dict(submit_errors or {})
        self.tabs = {}
        self.next_tab = 1
        self.on_call = None

    def tag_of(self, prompt):
        return prompt.replace("prompt for ", "")

    def command(self, op, timeout=30, **kw):
        self.calls.append((op, kw))
        if self.on_call:
            self.on_call(op, kw)
        if op == "openTab":
            tab = self.next_tab
            self.next_tab += 1
            self.tabs[tab] = None
            return {"tabId": tab}
        if op == "submit":
            tag = self.tag_of(kw["prompt"])
            err = self.submit_errors.pop(tag, None)
            if err:
                raise err
            self.tabs[kw["tabId"]] = tag
            return {"turnCount": 0}
        if op == "followUp":
            return {"turnCount": 1}
        if op == "status":
            tag = self.tabs[kw["tabId"]]
            script = self.status_script.setdefault(tag, [{"state": "image"}])
            st = script.pop(0) if len(script) > 1 else script[0]
            return {"url": "https://chatgpt.com/c/abc", **st}
        if op == "fetchImage":
            return {"ok": True, "mime": "image/png", "b64": PNG, "count": 1}
        if op in ("closeTab", "closeTabs"):
            return {"closed": True}
        raise AssertionError(op)

    def ops(self, name):
        return [kw for op, kw in self.calls if op == name]


@pytest.fixture
def env(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return tmp_path, out


def make(env, body, status_script=None, submit_errors=None, tabs=2, delay=30):
    tmp, out = env
    md = tmp / "cg.md"
    md.write_text(body, encoding="utf-8")
    p = Profile(tabs=tabs, delay_min=delay, delay_max=delay)
    p.rows[0] = QueueRow(enabled=True, md_path=str(md), out_dir=str(out))
    clock = Clock()
    bridge = FakeBridge(clock, status_script, submit_errors)
    events = queue.Queue()
    store = Store(tmp / "state.db")
    r = Runner(p, bridge, events, store, clock=clock.now, sleep=clock.sleep)
    return r, bridge, events, md, out, clock


def drain(events):
    out = []
    while not events.empty():
        out.append(events.get())
    return out


def states(evts):
    return [e[1] for e in evts if e[0] == "state"]


def job_events(evts, status):
    return [e[1].split("|")[1] for e in evts if e[0] == "job" and e[2] == status]


def test_happy_path_saves_png_and_marks_done(env):
    r, bridge, events, md, out, _ = make(env, section("cg a"), {"cg a": [{"state": "generating"}, {"state": "image"}]})
    r.run()
    assert (out / "cg a.png").exists()
    assert "- 已處理：true" in md.read_text(encoding="utf-8")
    evts = drain(events)
    assert job_events(evts, "done") == ["cg a"]
    assert states(evts)[-1] == "finished"
    assert bridge.ops("closeTabs")


def test_image_needs_two_stable_readings(env):
    r, bridge, *_ = make(env, section("cg a"), {"cg a": [{"state": "image"}]})
    r.run()
    statuses = bridge.ops("status")
    assert len(statuses) >= 2


def test_text_reply_followup_once_then_fail(env):
    r, bridge, events, md, out, _ = make(env, section("cg a"), {"cg a": [{"state": "text"}]})
    r.run()
    assert len(bridge.ops("followUp")) == 1
    evts = drain(events)
    assert [e for e in evts if e[0] == "job" and e[2] == "failed"][-1][3] == "no_image"
    assert not (out / "cg a.png").exists()


def test_followup_waits_for_new_turn(env):
    r, bridge, *_ = make(env, section("cg a"), {"cg a": [{"state": "text"}]})
    r.run()
    after_turns = [kw["afterTurn"] for kw in bridge.ops("status")]
    assert 1 in after_turns  # follow-up 之後用新的 turnCount 查狀態


def test_text_then_image_after_followup(env):
    script = {"cg a": [{"state": "text"}, {"state": "text"}, {"state": "generating"}, {"state": "image"}]}
    r, bridge, events, md, out, _ = make(env, section("cg a"), script)
    r.run()
    assert (out / "cg a.png").exists()
    assert len(bridge.ops("followUp")) == 1


def test_refused_fails_without_followup(env):
    r, bridge, events, *_ = make(env, section("cg a"), {"cg a": [{"state": "refused"}]})
    r.run()
    assert bridge.ops("followUp") == []
    evts = drain(events)
    assert [e[3] for e in evts if e[0] == "job" and e[2] == "failed"] == ["refused"]


def test_limit_waits_then_retries_same_job(env):
    script = {"cg a": [{"state": "limit", "message": "Try again in 1 hour"}, {"state": "image"}]}
    r, bridge, events, md, out, clock = make(env, section("cg a"), script)
    submit_times = []
    bridge.on_call = lambda op, kw: submit_times.append(clock.t) if op == "submit" else None
    r.run()
    assert len(submit_times) == 2
    assert submit_times[1] - submit_times[0] >= 3600 + 120
    assert (out / "cg a.png").exists()
    assert "limit_wait" in states(drain(events))


def test_submit_limit_maps_to_wait(env):
    errors = {"cg a": BridgeError("try again in 2 hours", "LIMIT")}
    r, bridge, events, md, out, clock = make(env, section("cg a"), submit_errors=errors)
    r.run()
    assert len(bridge.ops("submit")) == 2
    assert (out / "cg a.png").exists()


def test_submit_needs_user_pauses_and_requeues(env):
    errors = {"cg a": BridgeError("login", "NEEDS_USER")}
    r, bridge, events, md, out, clock = make(env, section("cg a"), submit_errors=errors)
    resumed = []

    def on_call(op, kw):
        if op == "submit" and not resumed and len(bridge.ops("submit")) == 1:
            pass
    bridge.on_call = on_call
    original_tick = r._tick

    def tick():
        original_tick()
        if r.scheduler.paused and not resumed:
            evts = drain(events)
            assert ("state", "needs_user", "login") in evts
            resumed.append(True)
            r.resume()
    r._tick = tick
    r.run()
    assert resumed and (out / "cg a.png").exists()


def test_needs_user_status_releases_slot_and_emits_once(env):
    r, bridge, events, md, out, clock = make(env, section("cg a"), {"cg a": [{"state": "needs_user", "message": "challenge"}]})
    seen = []
    original_tick = r._tick

    def tick():
        original_tick()
        if r.scheduler.paused:
            seen.append(True)
            if len(seen) == 5:
                r.stop()
    r._tick = tick
    r.run()
    evts = drain(events)
    assert [e for e in evts if e[0] == "state" and e[1] == "needs_user"] == [("state", "needs_user", "challenge")]
    assert bridge.ops("closeTab")
    assert not r.scheduler.running


def test_timeout_fails(env):
    r, bridge, events, *_ = make(env, section("cg a"), {"cg a": [{"state": "generating"}]})
    r.run()
    evts = drain(events)
    assert [e[3] for e in evts if e[0] == "job" and e[2] == "failed"] == ["timeout"]


def test_concurrency_respects_tabs(env):
    body = section("a") + section("b") + section("c")
    script = {t: [{"state": "generating"}] * 3 + [{"state": "image"}] for t in "abc"}
    r, bridge, events, md, out, clock = make(env, body, script, tabs=2, delay=5)
    peak = []
    bridge.on_call = lambda op, kw: peak.append(len(r.scheduler.running))
    r.run()
    assert max(peak) <= 2
    assert all((out / f"{t}.png").exists() for t in "abc")


def test_send_delay_between_submits(env):
    body = section("a") + section("b")
    r, bridge, events, md, out, clock = make(env, body, tabs=2, delay=30)
    times = []
    bridge.on_call = lambda op, kw: times.append(clock.t) if op == "submit" else None
    r.run()
    assert times[1] - times[0] >= 30


def test_diff_job_runs_after_base_in_same_run(env):
    body = section("base") + section("diff", base="base")
    r, bridge, events, md, out, clock = make(env, body)
    r.run()
    submits = bridge.ops("submit")
    assert [s["prompt"] for s in submits] == ["prompt for base", "prompt for diff"]
    assert submits[1]["images"][0]["name"] == "base.png"
    assert (out / "diff.png").exists()


def test_submit_error_closes_tab_and_next_job_gets_new_tab(env):
    body = section("a") + section("b")
    errors = {"a": BridgeError("x", "UPLOAD_FAILED")}
    r, bridge, *_ = make(env, body, submit_errors=errors, tabs=1, delay=5)
    r.run()
    closed = [kw["tabId"] for kw in bridge.ops("closeTab")]
    first_tab = bridge.ops("submit")[0]["tabId"]
    assert first_tab in closed
    assert bridge.ops("submit")[1]["tabId"] != first_tab


def test_writeback_failure_no_resubmit(env, monkeypatch):
    def boom(path, tag):
        raise PermissionError("locked")
    monkeypatch.setattr(runner_mod, "mark_done", boom)
    r, bridge, events, md, out, clock = make(env, section("cg a"))
    original_tick = r._tick
    count = []

    def tick():
        original_tick()
        count.append(1)
        if len(count) > 200:
            r.stop()
    r._tick = tick
    r.run()
    assert len(bridge.ops("submit")) == 1
    evts = drain(events)
    assert [e[3] for e in evts if e[0] == "job" and e[2] == "failed"] == ["writeback_failed"]
    assert ("state", "needs_user", "writeback_failed") in evts


def test_stop_lets_inflight_finish_then_closes(env):
    body = section("a") + section("b")
    script = {"a": [{"state": "generating"}] * 3 + [{"state": "image"}]}
    r, bridge, events, md, out, clock = make(env, body, script, tabs=1)
    stopped = []

    def on_call(op, kw):
        if op == "submit" and not stopped:
            stopped.append(True)
            r.stop()
    bridge.on_call = on_call
    r.run()
    assert (out / "a.png").exists()
    assert not (out / "b.png").exists()
    assert len(bridge.ops("submit")) == 1
    assert bridge.ops("closeTabs")
    assert states(drain(events))[-1] == "finished"


def test_scan_overlays_done(env):
    r, bridge, events, *_ = make(env, section("cg a"))
    r.run()
    scans = [e for e in drain(events) if e[0] == "scan"]
    assert scans[-1][1][0].status == "done"


def test_limit_expiry_while_paused_stays_paused_then_finishes(env):
    script = {"cg a": [{"state": "limit", "message": "Try again in 1 hour"}, {"state": "image"}]}
    r, bridge, events, md, out, clock = make(env, section("cg a"), script)
    flags = {"paused": False, "resumed": False}
    original_tick = r._tick

    def tick():
        original_tick()
        if r.scheduler.limit_until and not flags["paused"]:
            flags["paused"] = True
            r.pause()
        if flags["paused"] and not flags["resumed"] and r.scheduler.limit_until is None \
                and r._state and r._state[0] != "limit_wait":
            assert r._state[0] == "paused", r._state
            flags["resumed"] = True
            r.resume()
    r._tick = tick
    r.run()
    assert flags["resumed"] and (out / "cg a.png").exists()


def test_status_none_is_transient(env):
    r, bridge, events, md, out, clock = make(env, section("cg a"), {"cg a": [{"state": "image"}]})
    original = bridge.command
    calls = {"n": 0}

    def command(op, timeout=30, **kw):
        if op == "status" and calls["n"] < 2:
            calls["n"] += 1
            bridge.calls.append((op, kw))
            return None
        return original(op, timeout=timeout, **kw)
    bridge.command = command
    r.run()
    assert (out / "cg a.png").exists()
    assert "finished" in states(drain(events))


def test_consecutive_failures_pause(env):
    body = "".join(section(t) for t in "abcde")
    script = {t: [{"state": "refused"}] for t in "abcde"}
    r, bridge, events, md, out, clock = make(env, body, script, tabs=1, delay=5)
    original_tick = r._tick

    def tick():
        original_tick()
        if r.scheduler.paused:
            r.stop()
    r._tick = tick
    r.run()
    evts = drain(events)
    assert ("state", "needs_user", "consecutive_failures") in evts
    assert len(bridge.ops("submit")) == 3
