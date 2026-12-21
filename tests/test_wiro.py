import hashlib
import hmac
import io
import json
import queue
import urllib.error

import pytest
from PIL import Image

from jobs import QueueRow
from profiles import Profile, load_profile, save_profile
from store import Store
from wiro import (MODELS, WiroClient, WiroError, load_keys, max_refs, model_params, save_keys, task_cost,
                  task_outcome)
from wiro_runner import TASK_PREFIX, WiroRunner


def png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "PNG")
    return buf.getvalue()


PNG = png_bytes()


class Resp:
    def __init__(self, body: bytes):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpen:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return Resp(r if isinstance(r, bytes) else json.dumps(r).encode())


def http_error(code, body=b"{}"):
    return urllib.error.HTTPError("https://api.wiro.ai/v1/x", code, "err", {}, io.BytesIO(body))


# ---- 用戶端 ----

def test_run_sends_multipart_with_every_reference_image_and_key_header():
    op = FakeOpen([{"result": True, "errors": [], "taskid": "123"}])
    c = WiroClient("KEY", "bytedance/seedream-v4", {"size": "2048x2048"}, urlopen=op)
    assert c.run("畫一隻貓", [("base.png", "image/png", b"AAA"), ("lido.jpg", "image/jpeg", b"BBB")]) == "123"
    req = op.requests[0]
    assert req.full_url == "https://api.wiro.ai/v1/Run/bytedance/seedream-v4"
    assert req.get_header("X-api-key") == "KEY"
    body = req.data
    assert body.count(b'name="inputImage"') == 2
    assert "畫一隻貓".encode() in body and b'name="size"' in body
    assert b"AAA" in body and b"BBB" in body


def test_signature_headers_when_secret_given():
    op = FakeOpen([{"result": True, "taskid": "1"}])
    c = WiroClient("KEY", "m/x", api_secret="SEC", urlopen=op, clock=lambda: 1700000000)
    c.run("p", [])
    req = op.requests[0]
    assert req.get_header("X-nonce") == "1700000000"
    expected = hmac.new(b"KEY", b"SEC1700000000", hashlib.sha256).hexdigest()
    assert req.get_header("X-signature") == expected


@pytest.mark.parametrize("reply,code", [
    (http_error(401), "AUTH"), (http_error(403), "AUTH"), (http_error(429), "RATE"),
    ({"result": False, "errors": [{"code": 96, "message": "concurrent limit"}]}, "CONCURRENCY"),
    ({"result": False, "errors": [{"code": 97, "message": "Insufficient balance"}]}, "BALANCE"),
    ({"result": False, "errors": [{"code": 1, "message": "bad"}]}, "API"),
    (urllib.error.URLError("down"), "NETWORK"), (b"not json", "BAD_RESPONSE"),
])
def test_error_mapping(reply, code):
    c = WiroClient("KEY", "m/x", urlopen=FakeOpen([reply]))
    with pytest.raises(WiroError) as e:
        c.run("p", [])
    assert e.value.code == code
    assert "KEY" not in str(e.value) and "http" not in str(e.value).lower().replace("http ", "")


def test_download_does_not_send_key():
    op = FakeOpen([PNG])
    c = WiroClient("KEY", "m/x", urlopen=op)
    assert c.download("https://cdn1.wiro.ai/a/0.png") == PNG
    assert op.requests[0].get_header("X-api-key") is None
    with pytest.raises(WiroError):
        c.download("http://evil/0.png")


def test_balance_best_effort():
    c = WiroClient("KEY", "m/x", urlopen=FakeOpen([{"result": True, "wallets": [{"currency": "USD", "balance": "12.5"}]}]))
    assert c.balance() == 12.5
    c = WiroClient("KEY", "m/x", urlopen=FakeOpen([{"result": True, "list": []}]))
    assert c.balance() is None


@pytest.mark.parametrize("task,state", [
    ({"status": "task_start"}, "running"),
    ({"status": "task_end", "pexit": "0"}, "running"),          # task_end 後還有後處理
    ({"status": "task_error", "pexit": "1"}, "running"),        # task_error 不是終點
    ({"status": "task_postprocess_end", "pexit": "0", "outputs": [{"url": "https://cdn1.wiro.ai/0.png"}]}, "image"),
    ({"status": "task_postprocess_end", "pexit": "0", "outputs": []}, "no_image"),
    ({"status": "task_postprocess_end", "pexit": "1", "debugerror": "Content moderation blocked"}, "refused"),
    ({"status": "task_postprocess_end", "pexit": "1", "debugerror": "CUDA OOM"}, "error"),
    ({"status": "task_cancel"}, "error"),
])
def test_task_outcome(task, state):
    assert task_outcome(task)[0] == state


def test_task_cost_prefers_charged():
    assert task_cost({"chargedcost": "0.02", "totalcost": "0.03"}) == 0.02
    assert task_cost({"chargedcost": None, "totalcost": "0.03"}) == 0.03
    assert task_cost({}) == 0.0


def test_model_params_defaults_and_validation():
    assert model_params("bytedance/seedream-v4") == {"size": "2048x2048", "watermark": "false", "maxImages": "1"}
    assert model_params("bytedance/seedream-v5-pro", {"resolution": "2k", "aspectRatio": "bogus"})["aspectRatio"] == "auto"
    assert model_params("someone/custom-model") == {}
    assert max_refs("bytedance/seedream-v5-pro") == 10 and max_refs("someone/custom-model") is None
    assert all(m.startswith("bytedance/seedream-v") for m in MODELS)


def test_keys_roundtrip(tmp_path):
    assert load_keys(tmp_path) == ("", "")
    save_keys(tmp_path, " K ", "S")
    assert load_keys(tmp_path) == ("K", "S")


def test_profile_keeps_wiro_settings(tmp_path):
    p = Profile(engine="wiro", wiro_model="bytedance/seedream-v5-pro", wiro_params={"bytedance/seedream-v5-pro": {"resolution": "2k"}},
                wiro_parallel=3, wiro_budget=1.5)
    save_profile(tmp_path, "w", p)
    q = load_profile(tmp_path, "w")
    assert (q.engine, q.wiro_model, q.wiro_parallel, q.wiro_budget) == ("wiro", "bytedance/seedream-v5-pro", 3, 1.5)
    assert q.wiro_params["bytedance/seedream-v5-pro"]["resolution"] == "2k"
    assert "api_key" not in (tmp_path / "w.json").read_text(encoding="utf-8")


# ---- 執行緒 ----

class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeClient:
    """script：tag → list of task dicts（最後一個重複）；run_errors：tag → [WiroError…]（依序丟）。"""

    def __init__(self, script=None, run_errors=None, model="bytedance/seedream-v4"):
        self.model = model
        self.script = script or {}
        self.run_errors = {k: list(v) for k, v in (run_errors or {}).items()}
        self.runs, self.killed, self.tasks = [], [], {}

    def run(self, prompt, images):
        tag = prompt.replace("prompt for ", "")
        errs = self.run_errors.get(tag)
        if errs:
            raise errs.pop(0)
        self.runs.append((tag, [n for n, _, _ in images]))
        tid = f"t-{tag}-{len(self.runs)}"
        self.tasks[tid] = tag
        return tid

    def detail(self, task_id):
        tag = self.tasks.get(task_id, task_id)
        seq = self.script.setdefault(tag, [{"status": "task_postprocess_end", "pexit": "0", "totalcost": "0.03",
                                            "outputs": [{"url": "https://cdn1.wiro.ai/0.png"}]}])
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def kill(self, task_id):
        self.killed.append(task_id)

    def download(self, url):
        return PNG


def section(tag, base="無"):
    return f"### {tag}\n- 參考圖片：無\n- 底圖：{base}\n- 已處理：\n\n```prompt\nprompt for {tag}\n```\n\n"


def make(tmp_path, body, client, **prof):
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    md = tmp_path / "cg.md"
    md.write_text(body, encoding="utf-8")
    p = Profile(engine="wiro", **prof)
    p.rows[0] = QueueRow(enabled=True, md_path=str(md), out_dir=str(out))
    clock = Clock()
    events = queue.Queue()
    store = Store(tmp_path / "state.db")
    r = WiroRunner(p, client, events, store, clock=clock.now, sleep=clock.sleep)
    return r, events, md, out, clock, store


def drain(events):
    out = []
    while not events.empty():
        out.append(events.get())
    return out


def run_until_paused_or_done(r):
    original = r._tick

    def tick():
        original()
        if r.scheduler.paused:
            r.stop()
    r._tick = tick
    r.run()


def test_success_saves_png_marks_md_and_tracks_cost(tmp_path):
    client = FakeClient()
    r, events, md, out, clock, store = make(tmp_path, section("a") + section("b", base="a"), client)
    r.run()
    assert [t for t, _ in client.runs] == ["a", "b"]
    assert client.runs[1][1] == ["a.png"]  # 底圖照網頁版規則帶上
    assert (out / "a.png").exists() and (out / "b.png").exists()
    assert md.read_text(encoding="utf-8").count("- 已處理：true") == 2
    assert abs(r.spent - 0.06) < 1e-9
    evts = drain(events)
    assert ("cost", 0.06) in [(e[0], round(e[1], 4)) for e in evts if e[0] == "cost"]
    assert store.stale() == []


def test_parallel_uses_wiro_setting_without_random_delay(tmp_path):
    client = FakeClient(script={t: [{"status": "task_start"}] * 3 + [
        {"status": "task_postprocess_end", "pexit": "0", "outputs": [{"url": "https://cdn1.wiro.ai/0.png"}]}]
        for t in "abc"})
    r, *_ = make(tmp_path, "".join(section(t) for t in "abc"), client, wiro_parallel=3, tabs=1, delay_min=90, delay_max=90)
    assert r.scheduler.tabs == 3 and r.scheduler.delay_max == 0
    r._tick()
    r._tick()
    r._tick()
    assert len(client.runs) == 3


def test_refusal_is_recorded_without_retry(tmp_path):
    from failures import read_failures
    client = FakeClient(script={"a": [{"status": "task_postprocess_end", "pexit": "1", "debugerror": "unsafe content blocked"}]})
    r, events, md, out, *_ = make(tmp_path, section("a"), client)
    r.run()
    assert len(client.runs) == 1
    rows = read_failures(out)
    assert rows[0]["reason"] == "被 ChatGPT 拒絕" or "拒絕" in rows[0]["reason"]
    assert "unsafe" in rows[0]["reply"]
    assert "- 失敗次數：1\n" in md.read_text(encoding="utf-8")


def test_wiro_failure_threshold_blocks_dispatch(tmp_path):
    client = FakeClient()
    body = section("a").replace("- 已處理：\n", "- 已處理：\n- 失敗次數：3\n")
    r, events, md, out, *_ = make(tmp_path, body, client)
    r.run()
    assert client.runs == []


def test_concurrency_limit_waits_then_resends(tmp_path):
    client = FakeClient(run_errors={"a": [WiroError("CONCURRENCY")]})
    r, events, md, out, clock, _ = make(tmp_path, section("a"), client)
    r.run()
    assert [t for t, _ in client.runs] == ["a"]
    assert (out / "a.png").exists()
    assert "limit_wait" in [e[1] for e in drain(events) if e[0] == "state"]


@pytest.mark.parametrize("code,reason", [("BALANCE", "wiro_balance"), ("AUTH", "wiro_auth")])
def test_balance_and_auth_pause_for_user(tmp_path, code, reason):
    client = FakeClient(run_errors={"a": [WiroError(code)]})
    r, events, *_ = make(tmp_path, section("a"), client)
    run_until_paused_or_done(r)
    assert ("state", "needs_user", reason) in drain(events)


def test_failures_are_not_retried_and_do_not_pause(tmp_path):
    # Wiro 不重試：每張失敗只送一次，也不因連續失敗停下來
    bad = [{"status": "task_postprocess_end", "pexit": "1", "debugerror": "unsafe blocked"}]
    client = FakeClient(script={t: bad for t in "abcde"})
    r, events, *_ = make(tmp_path, "".join(section(t) for t in "abcde"), client)
    run_until_paused_or_done(r)
    assert [t for t, _ in client.runs] == list("abcde")
    evts = drain(events)
    assert not [e for e in evts if e[0] == "state" and e[1] in ("needs_user", "limit_wait")]
    assert len([e for e in evts if e[0] == "job" and e[2] == "failed"]) == 5


def test_budget_stops_before_next_send(tmp_path):
    client = FakeClient()
    r, events, *_ = make(tmp_path, "".join(section(t) for t in "abc"), client, wiro_budget=0.05)
    run_until_paused_or_done(r)
    assert len(client.runs) == 2  # 0.03 → 0.06 超過 0.05，第三張不送
    assert ("state", "needs_user", "wiro_budget") in drain(events)


def test_timeout_kills_task(tmp_path):
    client = FakeClient(script={"a": [{"status": "task_start"}]})
    r, events, md, out, *_ = make(tmp_path, section("a"), client, wiro_timeout_min=1)
    r.run()
    assert client.killed == ["t-a-1"]
    assert not (out / "a.png").exists()


def test_too_many_refs_fails_before_sending(tmp_path):
    client = FakeClient(model="bytedance/seedream-v5-pro")
    r, events, md, out, *_ = make(tmp_path, section("a"), client)
    import jobs as jobs_mod
    original = jobs_mod.build_jobs

    def many(rows, shared, failure_limit=3, provider="gpt"):
        js, errs = original(rows, shared, failure_limit, provider)
        for j in js:
            j.images = [out / f"x{i}.png" for i in range(11)]
        return js, errs
    import runner as runner_mod
    runner_mod.build_jobs = many
    try:
        r.run()
    finally:
        runner_mod.build_jobs = original
    assert client.runs == []
    assert [e[3] for e in drain(events) if e[0] == "job" and e[2] == "failed"] == ["too_many_refs"]
    assert "失敗次數" not in md.read_text(encoding="utf-8")


def test_task_from_closed_session_is_collected_not_resent(tmp_path):
    client = FakeClient()
    r, events, md, out, clock, store = make(tmp_path, section("a"), client)
    from jobs import job_key
    key = job_key(md, "a")
    store.mark_running(key, str(md), "a")
    store.set_conversation(key, TASK_PREFIX + "old-task")
    client.tasks["old-task"] = "a"
    r.run()
    assert client.runs == []
    assert (out / "a.png").exists()


def test_max_jobs_limits_paid_sends(tmp_path):
    client = FakeClient()
    r, events, md, out, *_ = make(tmp_path, "".join(section(t) for t in "abcd"), client, wiro_parallel=3)
    r.max_jobs = 2
    r.run()
    assert [t for t, _ in client.runs] == ["a", "b"]
