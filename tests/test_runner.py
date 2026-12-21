import io
import json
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
    return (f"### {tag}\n- 參考圖片：{cast}\n- 底圖：{base}\n- 已處理：\n\n"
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


class FakeWindows:
    """取代 chrome.ToolWindows：記錄 track / minimize，不碰真的視窗。"""

    def __init__(self):
        self.tracked = 0
        self.minimized = 0

    def track(self, action):
        self.tracked += 1
        return action()

    def minimize(self):
        self.minimized += 1


TEST_KEYWORDS = "暴力, 恐怖, 仇恨, 詐欺, 詐騙, 血腥"


@pytest.fixture
def env(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return tmp_path, out


def make(env, body, status_script=None, submit_errors=None, tabs=2, delay=30):
    tmp, out = env
    md = tmp / "cg.md"
    md.write_text(body, encoding="utf-8")
    # 發布版預設關鍵字是空白；測試自己指定一組中性判定詞
    p = Profile(tabs=tabs, delay_min=delay, delay_max=delay, r18_keywords=TEST_KEYWORDS)
    p.rows[0] = QueueRow(enabled=True, md_path=str(md), out_dir=str(out))
    clock = Clock()
    bridge = FakeBridge(clock, status_script, submit_errors)
    events = queue.Queue()
    store = Store(tmp / "state.db")
    r = Runner(p, bridge, events, store, clock=clock.now, sleep=clock.sleep, windows=FakeWindows())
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


def test_existing_output_is_kept_and_numbered_copy_marks_done(env):
    r, bridge, events, md, out, clock = make(env, section("ch_ch04_03"))
    original = out / "ch_ch04_03.png"
    original.write_bytes(b"original")
    r.run()
    assert original.read_bytes() == b"original"
    assert (out / "ch_ch04_03_02.png").read_bytes().startswith(b"\x89PNG")
    assert "已處理：true" in md.read_text(encoding="utf-8")
    assert job_events(drain(events), "done") == ["ch_ch04_03"]


def test_happy_path_saves_png_and_marks_done(env):
    r, bridge, events, md, out, _ = make(env, section("cg a"), {"cg a": [{"state": "generating"}, {"state": "image"}]})
    r.run()
    assert (out / "cg a.png").exists()
    assert "- 已處理：true" in md.read_text(encoding="utf-8")
    evts = drain(events)
    assert job_events(evts, "done") == ["cg a"]
    assert states(evts)[-1] == "finished"
    assert bridge.ops("closeTabs")


def test_gpt_saves_both_images_without_reloading(env, monkeypatch):
    waiting = {"state": "generating", "turnCount": 1}
    status_script = {"two": [waiting] * 25 + [{"state": "image", "turnCount": 2}]}
    runner, bridge, events, md, out, _ = make(env, section("two"), status_script)
    original_command = bridge.command

    def command(op, **kwargs):
        if op == "fetchImage":
            return {"images": [{"b64": PNG}, {"b64": PNG}], "count": 2}
        return original_command(op, **kwargs)

    monkeypatch.setattr(bridge, "command", command)
    runner.run()

    assert len(bridge.ops("submit")) == 1
    assert not bridge.ops("reload")
    assert sorted(path.name for path in out.glob("*.png")) == ["two.png", "two_02.png"]
    assert "- 已處理：true" in md.read_text(encoding="utf-8")
    assert job_events(drain(events), "done") == ["two"]


@pytest.mark.parametrize("reply", [
    "錯誤類型：moderation_blocked（sexual）",
    "圖片生成系統在輸入審查階段拒絕了原始 Prompt。",
    "安全檢查階段：output（輸出階段）。生成結果遭到安全系統攔截。",
    "字" * 350 + "原始 Prompt 在輸入審查階段遭攔截。",
])
def test_moderation_restarts_once_then_skips_without_followup(env, reply):
    import json
    r, bridge, events, md, out, _ = make(env, section("a") + section("b"),
        {"a": [{"state": "text", "reply": reply}]}, tabs=1)
    r.run()
    sends = bridge.ops("submit")
    assert [s["prompt"] for s in sends] == ["prompt for a", "prompt for a", "prompt for b"]
    assert sends[0]["tabId"] != sends[1]["tabId"]
    assert bridge.ops("followUp") == []
    assert not (out / "a.png").exists() and (out / "b.png").exists()
    assert "待審" not in md.read_text(encoding="utf-8")
    evts = drain(events)
    assert "needs_user" not in states(evts)
    assert job_events(evts, "skipped") == ["a"]
    records = [json.loads(line) for line in (out / "_審查紀錄.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["attempt"] for row in records] == [1, 2]
    assert all(row["tag"] == "a" and row["reply"] == reply for row in records)


def test_moderation_retry_preserves_payload_and_counts_once_at_quota(env):
    r, bridge, events, md, out, clock = make(env, section("a"),
        {"a": [{"state": "refused", "reply": "moderation_blocked"}] * 2 + [{"state": "image"}]}, tabs=1)
    r.max_jobs = 1
    from dataclasses import replace
    from jobs import build_jobs
    ref = out / "ref.png"
    ref.write_bytes(b"first-reference")
    job = replace(build_jobs(r.profile.rows, "")[0][0], images=[ref])
    r._start(job)
    first = bridge.ops("submit")[0]
    ref.write_bytes(b"changed-reference")
    r.profile.prompt_prefix_gpt = "changed-prefix"
    for _ in range(60):
        clock.sleep(2)
        r._tick()
        if r.finished:
            break
    second = bridge.ops("submit")[1]
    assert (second["prompt"], second["images"]) == (first["prompt"], first["images"])
    assert (out / "a.png").exists()
    assert len(r._sent_keys) == 1
    assert len((out / "_審查紀錄.jsonl").read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.parametrize("reply", ["目前無法完成圖片生成。", "內容審查拒絕，分類 sexual。", "涉及暴力"])
def test_broad_refusals_do_not_restart_session(env, reply):
    r, bridge, events, *_ = make(env, section("a"), {"a": [{"state": "refused", "reply": reply}]})
    r.run()
    assert len(bridge.ops("submit")) == 1


def test_moderation_negative_statement_is_not_a_block():
    assert not runner_mod.is_moderation_blocked("已通過輸入審查階段，沒有被安全系統攔截。")


def test_random_runner_obeys_exclusions_and_run_quota(env):
    import random
    from jobs import build_jobs
    r, bridge, events, md, out, _ = make(env, "".join(section(t) for t in "abcd"), tabs=1, delay=0)
    r.profile.random_order = True
    r._apply_profile(r.profile)
    r.scheduler.rng = random.Random(0)
    r.excluded = {build_jobs(r.profile.rows, "")[0][3].key}
    r.max_jobs = 2
    r.run()
    sends = [s["prompt"] for s in bridge.ops("submit")]
    assert sends[0] == "prompt for b"
    assert len(sends) == len(set(sends)) == 2
    assert "prompt for d" not in sends


def test_moderation_pending_retry_respects_pause_stop_and_original_timeout(env):
    from jobs import build_jobs
    r, bridge, events, md, out, clock = make(env, section("a"),
        {"a": [{"state": "text", "reply": "moderation_blocked"}]}, tabs=1, delay=30)
    r.job_timeout = 60
    r._start(build_jobs(r.profile.rows, "")[0][0])
    r.pause()
    for _ in range(2):
        clock.sleep(6)
        r._tick()
    assert len(bridge.ops("submit")) == 1
    assert r._moderation_pending
    clock.sleep(61)
    r.resume()
    r._tick()
    assert len(bridge.ops("submit")) == 1
    assert list(r.scheduler.failed_this_run.values()) == ["timeout"]


def test_moderation_retry_keeps_snapshot_if_new_tab_temporarily_fails(env):
    from jobs import build_jobs
    r, bridge, events, md, out, clock = make(env, section("a"),
        {"a": [{"state": "text", "reply": "moderation_blocked"}] * 2 + [{"state": "image"}]}, tabs=1, delay=30)
    r._start(build_jobs(r.profile.rows, "")[0][0])
    for _ in range(2):
        clock.sleep(6)
        r._tick()
    def fail_once(op, kw):
        if op == "openTab":
            bridge.on_call = None
            raise BridgeError("TIMEOUT")
    bridge.on_call = fail_once
    clock.sleep(30)
    r._tick()
    r.profile.prompt_prefix_gpt = "changed-prefix"
    r.resume()
    for _ in range(20):
        clock.sleep(6)
        r._tick()
        if r.finished:
            break
    assert [s["prompt"] for s in bridge.ops("submit")] == ["prompt for a"] * 2


def test_refused_written_to_failure_list_with_reply(env):
    from failures import read_failures
    reply = "非常抱歉，但我們創作的圖像可能違反了我們關於暴力、血腥或恐怖內容的防範機制。"
    r, bridge, events, md, out, _ = make(env, section("cg a"), {"cg a": [{"state": "refused", "reply": reply}]})
    r.run()
    rows = read_failures(out)
    assert [(x["md"], x["tag"], x["reason"]) for x in rows] == [("cg.md", "cg a", "被 ChatGPT 拒絕（違規）")]
    assert "恐怖內容" in rows[0]["reply"]
    assert "- 已處理：\n" in md.read_text(encoding="utf-8")  # MD 不寫失敗原因


R18_REPLY = "非常抱歉，但我們創作的圖像可能違反了我們關於暴力、血腥或恐怖內容的防範機制。如果你認為此判定有誤，請重試或編輯你的提示詞。"


def test_final_failure_counts_once_after_retries_and_blocks_next_run(env):
    body = section("cg a").replace("- 已處理：\n", "- 已處理：\n- 失敗次數：2\n")
    r, bridge, events, md, out, clock = make(env, body, {"cg a": [{"state": "refused", "reply": R18_REPLY}]})
    r.run()
    assert "- 失敗次數：3\n" in md.read_text(encoding="utf-8")
    assert len(bridge.ops("followUp")) == 3
    r2 = Runner(r.profile, bridge, events, r.store, clock=clock.now, sleep=clock.sleep, windows=FakeWindows())
    r2.run()
    assert len(bridge.ops("submit")) == 1


def test_success_preserves_failure_history(env):
    body = section("cg a").replace("- 已處理：\n", "- 已處理：\n- 失敗次數：2\n")
    r, bridge, events, md, out, clock = make(env, body)
    r.run()
    assert "- 已處理：true\n- 失敗次數：2\n" in md.read_text(encoding="utf-8")


def test_cooldown_does_not_resend_jobs_at_failure_threshold(env):
    body = "".join(section(f"cg {tag}").replace("- 已處理：\n", "- 已處理：\n- 失敗次數：2\n") for tag in "abc")
    r, bridge, events, md, out, clock = make(env, body, {f"cg {tag}": [{"state": "refused"}] for tag in "abc"})
    r.run()
    assert len(bridge.ops("submit")) == 3
    assert md.read_text(encoding="utf-8").count("- 失敗次數：3") == 3


def test_failure_count_write_error_pauses_and_preserves_md(env, monkeypatch):
    r, bridge, events, md, out, clock = make(env, section("cg a"), {"cg a": [{"state": "refused", "reply": R18_REPLY}]})
    def locked(*args):
        raise PermissionError("locked")
    monkeypatch.setattr(runner_mod, "increment_failure", locked)
    for _ in range(30):
        r._tick()
        clock.sleep(5)
        if r.scheduler.paused:
            break
    assert r.scheduler.paused
    assert ("state", "needs_user", "failure_count_write_failed") in drain(events)
    assert "失敗次數" not in md.read_text(encoding="utf-8")


@pytest.mark.parametrize("reply", [R18_REPLY, "這張圖含有暴力元素", "涉及恐怖暗示", "人物血腥"])
def test_r18_refusal_is_classified(env, reply):
    r, bridge, events, *_ = make(env, section("cg a"), {"cg a": [{"state": "refused", "reply": reply}]})
    r.run()
    evts = drain(events)
    assert [e[3] for e in evts if e[0] == "job" and e[2] == "failed"] == ["refused_r18"]


def run_until_paused_or_done(r):
    original_tick = r._tick

    def tick():
        original_tick()
        if r.scheduler.paused:
            r.stop()  # 暫停就結束這輪，測試不會卡住
    r._tick = tick
    r.run()


def test_r18_refusals_do_not_trip_circuit_breaker(env):
    # 違規被擋＝ChatGPT 正常在回應，不是額度偵測失靈，連續幾張都不該暫停
    body = "".join(section(t) for t in "abcde")
    script = {t: [{"state": "refused", "reply": R18_REPLY}] for t in "abcde"}
    r, bridge, events, *_ = make(env, body, script, tabs=1, delay=5)
    run_until_paused_or_done(r)
    evts = drain(events)
    assert ("state", "needs_user", "consecutive_failures") not in evts
    assert len(bridge.ops("submit")) == 5


def test_other_refusals_still_trip_circuit_breaker(env):
    body = "".join(section(t) for t in "abcde")
    script = {t: [{"state": "refused", "reply": "我無法協助這個請求。"}] for t in "abcde"}
    r, bridge, events, *_ = make(env, body, script, tabs=1, delay=5)
    run_until_paused_or_done(r)
    evts = drain(events)
    assert ("state", "needs_user", "consecutive_failures") in evts
    assert len(bridge.ops("submit")) == 6  # 3 張 + 冷卻後重送同 3 張


@pytest.mark.parametrize("flicker", [{"state": "refused", "reply": "違反"}, {"state": "limit", "message": "rate limit"}])
def test_single_refused_or_limit_reading_is_not_trusted(env, flicker):
    # 被拒／額度也要連續兩次一樣才採用，避免 ChatGPT 改版後狀態標示不準造成誤判
    r, bridge, events, md, out, _ = make(env, section("cg a"), {"cg a": [flicker, {"state": "image"}]})
    r.run()
    assert (out / "cg a.png").exists()
    assert job_events(drain(events), "failed") == []


def test_refused_needs_two_readings(env):
    r, bridge, events, *_ = make(env, section("cg a"), {"cg a": [{"state": "refused", "reply": "違反"}]})
    r.run()
    assert len(bridge.ops("status")) >= 2
    assert job_events(drain(events), "failed") == ["cg a"]


def test_resume_with_new_settings_applies_them(env):
    # 暫停時改的設定（節奏、補送文字、佇列）按繼續後要套用到這一輪
    r, bridge, events, md, out, clock = make(env, section("cg a"), {"cg a": [{"state": "image"}]}, tabs=2, delay=30)
    new = Profile(tabs=5, delay_min=0, delay_max=3, limit_wait_min=7, job_timeout_min=33, followup_text="改過的補送")
    new.rows = r.profile.rows
    r.pause()
    r.resume(new)
    r._apply_controls()
    s = r.scheduler
    assert (s.tabs, s.delay_min, s.delay_max, s.limit_wait) == (5, 0, 3, 7 * 60)
    assert r.job_timeout == 33 * 60
    assert r.profile.followup_text == "改過的補送"
    assert r.profile is not new  # 存的是複本，GUI 之後再改不會影響這一輪


def test_unchecked_jobs_are_not_sent(env):
    from jobs import job_key
    body = "".join(section(t) for t in "abc")
    r, bridge, events, md, out, clock = make(env, body, tabs=1, delay=5)
    r.excluded = frozenset({job_key(md, "a"), job_key(md, "c")})
    r.run()
    assert [bridge.tag_of(kw["prompt"]) for kw in bridge.ops("submit")] == ["b"]
    assert not (out / "a.png").exists() and (out / "b.png").exists()
    assert md.read_text(encoding="utf-8").count("- 已處理：\n") == 2  # 未勾選的不寫 MD


def test_resume_applies_new_selection(env):
    # 暫停時改勾選，按繼續後才生效
    from jobs import job_key
    body = "".join(section(t) for t in "ab")
    r, bridge, events, md, out, clock = make(env, body, tabs=1, delay=5)
    r.pause()
    r.resume(r.profile, excluded={job_key(md, "a")})
    r.run()
    assert [bridge.tag_of(kw["prompt"]) for kw in bridge.ops("submit")] == ["b"]


def test_resume_with_fewer_tabs_closes_idle_extra_tabs(env):
    r, bridge, *_ = make(env, section("cg a"), tabs=3)
    from runner import Slot
    r.slots = [Slot(tab_id=1), Slot(tab_id=2), Slot(tab_id=3)]
    new = Profile(tabs=1)
    new.rows = r.profile.rows
    r.resume(new)
    r._apply_controls()
    assert len(r.slots) == 1
    assert sorted(kw["tabId"] for kw in bridge.ops("closeTab")) == [2, 3]


def test_success_removes_old_failure_row(env):
    from failures import FILE_NAME, record_failure
    from datetime import datetime
    tmp, out = env
    record_failure(out, "cg.md", "cg a", "refused", "舊的被拒", datetime(2026, 10, 19, 9, 0))
    r, *_ = make(env, section("cg a"), {"cg a": [{"state": "image"}]})
    r.run()
    assert not (out / FILE_NAME).exists()


def test_leftover_tool_windows_closed_before_first_tab(env):
    # 上次工具異常結束留下的視窗，開始前先收掉
    r, bridge, *_ = make(env, section("cg a"), {"cg a": [{"state": "image"}]})
    r.run()
    ops = [op for op, _ in bridge.calls]
    assert ops[0] == "closeTabs"
    assert ops.index("closeTabs") < ops.index("openTab")


def test_tool_windows_minimized_from_python(env):
    # 擴充功能端縮小無效，openTab 要包在 ToolWindows.track 裡，送出後再補縮一次
    r, bridge, *_ = make(env, section("cg a"), {"cg a": [{"state": "image"}]})
    r.run()
    assert r.windows.tracked == len(bridge.ops("openTab")) == 1
    assert r.windows.minimized >= 1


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


@pytest.mark.parametrize("reply", ["涉及暴力", "涉及恐怖內容", "內容仇恨", "涉及詐欺", "涉及詐騙", "涉及血腥"])
def test_r18_refusal_retries_three_times_then_records_failure(env, reply):
    from failures import read_failures
    r, bridge, events, md, out, _ = make(env, section("cg a"),
                                       {"cg a": [{"state": "refused", "reply": reply}]})
    r.run()
    assert [call["text"] for call in bridge.ops("followUp")] == ["請重試一次"] * 3
    assert read_failures(out)[0]["reason"] == "被 ChatGPT 拒絕（違規）"
    assert not (out / "cg a.png").exists()
    assert "已處理：true" not in md.read_text(encoding="utf-8")


def test_r18_retry_can_produce_image(env):
    script = {"cg a": [{"state": "refused", "reply": "涉及仇恨"}] * 2 + [{"state": "image"}]}
    r, bridge, events, md, out, _ = make(env, section("cg a"), script)
    r.run()
    assert [call["text"] for call in bridge.ops("followUp")] == ["請重試一次"]
    assert (out / "cg a.png").exists()
    assert "已處理：true" in md.read_text(encoding="utf-8")


def test_r18_retry_budget_resets_for_next_job(env):
    script = {tag: [{"state": "refused", "reply": "涉及血腥"}] for tag in ("a", "b")}
    r, bridge, events, *_ = make(env, section("a") + section("b"), script, tabs=1)
    r.run()
    assert len(bridge.ops("followUp")) == 6
    assert "needs_user" not in states(drain(events))


def test_r18_retry_after_normal_text_followup(env):
    script = {"cg a": [{"state": "text"}] * 2 + [{"state": "refused", "reply": "涉及血腥"}] * 2
              + [{"state": "image"}]}
    r, bridge, events, md, out, _ = make(env, section("cg a"), script)
    r.run()
    assert [call["text"] for call in bridge.ops("followUp")] == [
        "請直接生成圖片，不要提問。", "請重試一次"]
    assert (out / "cg a.png").exists()


def test_custom_r18_retry_settings(env):
    script = {"cg a": [{"state": "refused", "reply": "含有特殊自訂違規"}]}
    r, bridge, events, md, out, _ = make(env, section("cg a"), script)
    r.profile.r18_retry_limit = 1
    r.profile.r18_retry_text = "自訂覆寫文字"
    r.profile.r18_keywords = "特殊自訂違規"
    r.run()
    assert [call["text"] for call in bridge.ops("followUp")] == ["自訂覆寫文字"]


def test_r18_retry_limit_zero_disables_retry(env):
    script = {"cg a": [{"state": "refused", "reply": "涉及暴力"}]}
    r, bridge, events, md, out, _ = make(env, section("cg a"), script)
    r.profile.r18_retry_limit = 0
    r.run()
    assert bridge.ops("followUp") == []
    evts = drain(events)
    assert [e[3] for e in evts if e[0] == "job" and e[2] == "failed"] == ["refused_r18"]


def test_refused_fails_without_followup(env):
    r, bridge, events, *_ = make(env, section("cg a"), {"cg a": [{"state": "refused"}]})
    r.run()
    assert bridge.ops("followUp") == []
    evts = drain(events)
    assert [e[3] for e in evts if e[0] == "job" and e[2] == "failed"] == ["refused"]


def test_limit_waits_then_retries_same_job(env):
    script = {"cg a": [{"state": "limit", "message": "Try again in 1 hour"}] * 2 + [{"state": "image"}]}  # 真的額度會連續讀到
    r, bridge, events, md, out, clock = make(env, section("cg a"), script)
    r.profile.limit_keywords = "額度不足, 特殊上限"
    submit_times = []
    bridge.on_call = lambda op, kw: submit_times.append(clock.t) if op == "submit" else None
    r.run()
    assert len(submit_times) == 2
    assert all(call["limitKeywords"] == ["額度不足", "特殊上限"] for call in bridge.ops("submit"))
    assert all(call["limitKeywords"] == ["額度不足", "特殊上限"] for call in bridge.ops("status"))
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


def test_upload_failed_logs_diagnostics_detail(env):
    detail = "upload not finished before=0/0 images=2 accepted=2 diag={}"
    errors = {"a": BridgeError(detail, "UPLOAD_FAILED")}
    r, bridge, *_ = make(env, section("a"), submit_errors=errors, tabs=1, delay=5)
    logged = []
    r._log = lambda msg, level="INFO": logged.append(msg)
    r.run()
    assert any("submit -> UPLOAD_FAILED: " + detail in m for m in logged)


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
    script = {"cg a": [{"state": "limit", "message": "Try again in 1 hour"}] * 2 + [{"state": "image"}]}  # 真的額度會連續讀到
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
    assert len(bridge.ops("submit")) == 6
    assert [bridge.tag_of(kw["prompt"]) for kw in bridge.ops("submit")] == list("abcabc")


def test_cooldown_rounds_and_minutes_configurable(env):
    # 設定休息 7 分鐘、連續 3 輪：a b c 共失敗 3 輪（9 次）後才停
    body = "".join(section(t) for t in "abcde")
    script = {t: [{"state": "refused"}] for t in "abcde"}
    r, bridge, events, md, out, clock = make(env, body, script, tabs=1, delay=5)
    r.profile.breaker_cooldown_min = 7
    r.profile.breaker_cooldown_rounds = 3
    r.profile.failure_limit = 0  # 預設累計失敗 3 次就跳過，會讓第 4 批沒得重送
    submits = []
    bridge.on_call = lambda op, kw: submits.append((bridge.tag_of(kw["prompt"]), clock.t)) if op == "submit" else None
    original_tick = r._tick

    def tick():
        original_tick()
        if r.scheduler.paused:
            r.stop()
    r._tick = tick
    r.run()
    evts = drain(events)
    assert ("state", "needs_user", "consecutive_failures") in evts
    assert [t for t, _ in submits] == list("abc" * 4)
    assert 7 * 60 <= submits[3][1] - submits[2][1] < 10 * 60


def test_consecutive_failures_cool_down_then_resend(env):
    # 短時間額度用完：連續 3 張失敗 → 休息 10 分鐘 → 重送那 3 張，成功就繼續跑完
    body = "".join(section(t) for t in "abcd")
    script = {t: [{"state": "refused"}] * 2 + [{"state": "image"}] for t in "abc"}
    r, bridge, events, md, out, clock = make(env, body, script, tabs=1, delay=5)
    submits = []
    bridge.on_call = lambda op, kw: submits.append((bridge.tag_of(kw["prompt"]), clock.t)) if op == "submit" else None
    r.run()
    evts = drain(events)
    assert ("state", "needs_user", "consecutive_failures") not in evts
    assert "limit_wait" in states(evts)
    assert [t for t, _ in submits] == ["a", "b", "c", "a", "b", "c", "d"]
    assert submits[3][1] - submits[2][1] >= runner_mod.FAILURE_COOLDOWN
    for t in "abcd":
        assert (out / f"{t}.png").exists()
    from failures import read_failures
    assert read_failures(out) == []


def test_success_after_cooldown_rearms_fallback(env):
    # 冷卻後有成功過，下一串連續失敗應該再冷卻一次，而不是直接停下來
    body = "".join(section(t) for t in "abcdefg")
    script = {t: [{"state": "refused"}] * 2 + [{"state": "image"}] for t in "abcefg"}
    r, bridge, events, md, out, clock = make(env, body, script, tabs=1, delay=5)
    r.run()
    evts = drain(events)
    assert ("state", "needs_user", "consecutive_failures") not in evts
    for t in "abcdefg":
        assert (out / f"{t}.png").exists()


def test_max_jobs_stops_after_m_images(env):
    body = "".join(section(t) for t in "abcde")
    r, bridge, events, md, out, clock = make(env, body, tabs=2, delay=5)
    r.max_jobs = 2
    r.run()
    assert [bridge.tag_of(kw["prompt"]) for kw in bridge.ops("submit")] == ["a", "b"]
    assert "finished" in states(drain(events))


def test_max_jobs_counts_resent_image_once(env):
    # 額度等待後重送同一張不算第二張
    errors = {"a": BridgeError("try again in 2 hours", "LIMIT")}
    r, bridge, events, md, out, clock = make(env, section("a") + section("b"), submit_errors=errors, tabs=1)
    r.max_jobs = 1
    r.run()
    assert [bridge.tag_of(kw["prompt"]) for kw in bridge.ops("submit")] == ["a", "a"]
    assert (out / "a.png").exists() and not (out / "b.png").exists()


def test_resume_can_change_max_jobs(env):
    r, *_ = make(env, section("a"))
    r.resume(r.profile, max_jobs=7)
    r._apply_controls()
    assert r.max_jobs == 7


def test_submit_prepends_prompt_prefix(env):
    r, bridge, events, md, out, clock = make(env, section("a"))
    r.profile.provider = "gpt"
    r.profile.prompt_prefix_gpt = "CUSTOM_PREFIX"
    r.run()
    ops = bridge.ops("submit")
    assert len(ops) == 1
    assert ops[0]["prompt"].startswith("CUSTOM_PREFIX\n")


def _stop_when_paused(r):
    original_tick = r._tick

    def tick():
        original_tick()
        if r.scheduler.paused:
            r.stop()
    r._tick = tick


def test_prompt_specific_no_image_skips_breaker_but_stops_at_ten(env):
    # 違規重試後仍沒圖＝prompt 本身的問題：不走額度冷卻，連續 10 張才暫停
    tags = "abcdefghijkl"
    script = {t: [{"state": "refused", "reply": R18_REPLY}] * 2 + [{"state": "text"}] * 2 for t in tags}
    r, bridge, events, md, out, clock = make(env, "".join(section(t) for t in tags), script, tabs=1, delay=5)
    _stop_when_paused(r)
    r.run()
    evts = drain(events)
    assert ("state", "needs_user", "consecutive_prompt_failures") in evts
    assert "limit_wait" not in states(evts)
    assert ("state", "needs_user", "consecutive_failures") not in evts
    assert len(bridge.ops("submit")) == 10


def test_prompt_failure_streak_reset_by_success(env):
    tags = "abcdefghijkl"
    script = {t: [{"state": "refused", "reply": R18_REPLY}] * 2 + [{"state": "text"}] * 2 for t in tags if t != "f"}
    script["f"] = [{"state": "image"}]
    r, bridge, events, md, out, clock = make(env, "".join(section(t) for t in tags), script, tabs=1, delay=5)
    r.run()
    assert ("state", "needs_user", "consecutive_prompt_failures") not in drain(events)


def test_open_tab_failure_auto_retries_before_pausing(env):
    r, bridge, events, md, out, clock = make(env, section("cg a"))
    original = bridge.command
    calls = {"n": 0}

    def command(op, timeout=30, **kw):
        if op == "openTab" and calls["n"] < 2:
            calls["n"] += 1
            raise BridgeError("boom", "FAILED")
        return original(op, timeout=timeout, **kw)
    bridge.command = command
    r.run()
    evts = drain(events)
    assert "needs_user" not in states(evts)
    assert (out / "cg a.png").exists()


def test_open_tab_failure_pauses_after_retry_limit(env):
    r, bridge, events, md, out, clock = make(env, section("cg a"))
    original = bridge.command

    def command(op, timeout=30, **kw):
        if op == "openTab":
            raise BridgeError("boom", "FAILED")
        return original(op, timeout=timeout, **kw)
    bridge.command = command
    _stop_when_paused(r)
    r.run()
    assert ("state", "needs_user", "open_tab_failed") in drain(events)


def test_failure_log_records_full_reply_and_followup_turns(env):
    from failures import LOG_FILE_NAME
    first_reply = "第一輪文字回覆：" + "甲" * 400
    second_reply = "補送後還是沒出圖：" + "乙" * 400
    script = {"cg a": [{"state": "text", "reply": first_reply}] * 2
              + [{"state": "text", "reply": second_reply}] * 2}
    r, bridge, events, md, out, _ = make(env, section("cg a"), script)
    r.run()
    records = [json.loads(line) for line in (out / LOG_FILE_NAME).read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    rec = records[0]
    assert rec["outcome"] == "failed"
    assert rec["reason"] == "no_image"
    assert rec["tag"] == "cg a"
    assert rec["provider"] == "gpt"
    assert len(rec["turns"]) == 2
    assert rec["turns"][0]["step"] == "initial"
    assert rec["turns"][0]["sent_text"] is None
    assert rec["turns"][0]["reply"] == first_reply
    assert rec["turns"][1]["step"] == "followup"
    assert rec["turns"][1]["sent_text"] == r.profile.followup_text
    assert rec["turns"][1]["reply"] == second_reply


def test_failure_log_records_r18_retries_full_replies(env):
    from failures import LOG_FILE_NAME
    replies = [f"第{i}輪涉及暴力：" + "詳" * 350 for i in range(4)]
    script = {"cg a": [item for rep in replies for item in ({"state": "refused", "reply": rep},) * 2]}
    r, bridge, events, md, out, _ = make(env, section("cg a"), script)
    r.run()
    records = [json.loads(line) for line in (out / LOG_FILE_NAME).read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    rec = records[0]
    assert rec["outcome"] == "failed" and rec["reason"] == "refused_r18"
    assert [t["step"] for t in rec["turns"]] == ["initial", "r18_retry", "r18_retry", "r18_retry"]
    assert [t["reply"] for t in rec["turns"]] == replies
    assert rec["turns"][1]["sent_text"] == "請重試一次"


def test_failure_log_records_recovered_after_followup_and_skips_direct_success(env):
    from failures import LOG_FILE_NAME
    refusal = "涉及仇恨內容：" + "丙" * 350
    script = {
        "direct": [{"state": "image"}],
        "recovered": [{"state": "refused", "reply": refusal}] * 2 + [{"state": "image"}],
    }
    r, bridge, events, md, out, _ = make(env, section("direct") + section("recovered"), script, tabs=1)
    r.run()
    assert (out / "direct.png").exists() and (out / "recovered.png").exists()
    records = [json.loads(line) for line in (out / LOG_FILE_NAME).read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    rec = records[0]
    assert rec["tag"] == "recovered"
    assert rec["outcome"] == "done" and rec["reason"] is None
    assert len(rec["turns"]) == 2
    assert rec["turns"][0]["step"] == "initial" and rec["turns"][0]["reply"] == refusal
    assert rec["turns"][1]["step"] == "r18_retry" and rec["turns"][1]["state"] == "image"
    assert rec["turns"][1]["sent_text"] == "請重試一次"


def test_failure_log_preserves_turns_across_moderation_fresh_session(env):
    from failures import LOG_FILE_NAME
    mod_reply = "本次請求回傳 moderation_blocked：" + "丁" * 350
    script = {"cg a": [{"state": "refused", "reply": mod_reply}] * 2 + [{"state": "image"}]}
    r, bridge, events, md, out, _ = make(env, section("cg a"), script)
    r.run()
    assert (out / "cg a.png").exists()
    records = [json.loads(line) for line in (out / LOG_FILE_NAME).read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    rec = records[0]
    assert rec["outcome"] == "done" and rec["reason"] is None
    assert [t["step"] for t in rec["turns"]] == ["initial", "fresh_session"]
    assert rec["turns"][0]["state"] == "moderation_blocked" and rec["turns"][0]["reply"] == mod_reply
    assert rec["turns"][1]["state"] == "image"

