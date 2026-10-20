"""背景執行緒：讀佇列 → 派工作給擴充功能 → 收圖存檔 → 寫回 MD。

📖 設計說明：docs/superpowers/specs/2026-10-19-gpt-image-auto-producer-design.md §5–§7
GUI 透過 events queue 接收進度；控制（暫停/繼續/停止）用旗標，下一個 tick 生效。
"""
import base64
import copy
import dataclasses
import mimetypes
import threading
import time
from dataclasses import dataclass
from datetime import datetime

from bridge import BridgeError
from imaging import save_png
from jobs import build_jobs, job_key, output_path
from limits import parse_reset_time
from logger import _write_log, _write_log_header, format_elapsed
from mdspec import SpecError, mark_done
from scheduler import Scheduler

RUN_REASONS = ("no_image", "refused", "timeout", "tab_lost", "error", "writeback_failed")

CONSECUTIVE_FAILURE_LIMIT = 3
TICK = 2.0
STATUS_EVERY = 5.0
TIMEOUTS = {"openTab": 60, "submit": 240, "followUp": 120, "status": 20, "fetchImage": 60,
            "closeTab": 30, "closeTabs": 30}


@dataclass
class Slot:
    tab_id: int
    job: object = None          # Job 或 None（空閒）
    sent_at: float = 0.0
    last_status_at: float = 0.0
    after_turn: int = 0
    followed_up: bool = False
    conv_url: str | None = None
    stable: str | None = None   # 上一次讀到的 text/image，連續兩次相同才採用
    started_at: float = 0.0


class Runner(threading.Thread):
    def __init__(self, profile, bridge, events, store, clock=time.time, sleep=time.sleep):
        super().__init__(daemon=True)
        self.profile = copy.deepcopy(profile)
        self.bridge = bridge
        self.events = events
        self.store = store
        self.clock = clock
        self.sleep = sleep
        p = self.profile
        self.scheduler = Scheduler(p.tabs, p.delay_min, p.delay_max, p.limit_wait_min)
        self.job_timeout = p.job_timeout_min * 60
        self.slots: list[Slot] = []
        self.stopping = False
        self.finished = False
        self._last_scan = None
        self._state = None
        self._needs_user_reason = None
        self._consecutive_failures = 0
        self._lock = threading.Lock()
        self._pending_controls = []

    # ---- 控制（GUI 執行緒呼叫） ----

    def pause(self):
        self._control("pause")

    def resume(self):
        self._control("resume")

    def stop(self):
        self._control("stop")

    def resume_limit_now(self):
        self._control("resume_limit")

    def _control(self, name):
        with self._lock:
            self._pending_controls.append(name)

    def _apply_controls(self):
        with self._lock:
            controls, self._pending_controls = self._pending_controls, []
        for c in controls:
            if c == "pause":
                self.scheduler.paused = True
                self._emit_state("paused")
            elif c == "resume":
                self.scheduler.paused = False
                self._needs_user_reason = None
                self._emit_state("running")
            elif c == "stop":
                self.stopping = True
                self.scheduler.paused = True
                self._emit_state("stopping")
            elif c == "resume_limit":
                self.scheduler.resume_now()
                self._emit_state(*self._resting_state())

    def _resting_state(self):
        """離開額度等待時要回到的狀態：使用者按過暫停或還有待處理的事，就不能顯示「執行中」。"""
        if self.scheduler.paused:
            if self._needs_user_reason:
                return "needs_user", self._needs_user_reason
            return ("stopping", None) if self.stopping else ("paused", None)
        return "running", None

    # ---- 事件 ----

    def _emit(self, *event):
        self.events.put(event)

    def _emit_state(self, code, extra=None):
        if (code, extra) != self._state:
            self._state = (code, extra)
            self._emit("state", code, extra)

    def _log(self, msg, level="INFO"):
        _write_log(msg, level)
        self._emit("log", f"[{time.strftime('%H:%M:%S')}] [{level}] {msg}")

    def _job_event(self, job, status, reason=None):
        self._emit("job", job.key, status, reason)

    # ---- 主迴圈 ----

    def run(self):
        p = self.profile
        rows = sum(1 for r in p.rows if r.enabled and r.md_path.strip())
        self._t0 = self.clock()
        _write_log_header(f"Run | {rows} rows | tabs={p.tabs} delay={p.delay_min}-{p.delay_max}s "
                          f"limit_wait={p.limit_wait_min}m timeout={p.job_timeout_min}m")
        stale = self.store.stale()
        if stale:
            self._log(f"{len(stale)} job(s) were running when the app last closed; they will be redone", "WARN")
            self.store.clear_all_running()
        self._emit_state("running")
        try:
            while not self.finished:
                self._tick()
                if not self.finished:
                    self.sleep(TICK)
        except Exception as e:  # 背景執行緒不能悶著死掉
            self._log(f"runner crashed -> {type(e).__name__}", "FATAL")
            self._finish(crashed=True)

    def _tick(self):
        self._apply_controls()
        now = self.clock()
        for slot in list(self.slots):
            if slot.job is not None and now - slot.last_status_at >= STATUS_EVERY:
                self._poll(slot)
        # 查完狀態才掃描：剛存好的底圖要能讓差分在同一個 tick 解鎖
        jobs, errors = build_jobs(self.profile.rows, self.profile.shared_ref_dir)
        self._emit_scan(jobs, errors)
        self._update_wait_state()
        job = self.scheduler.next_job(jobs, self.clock())
        if job is not None and not self.stopping:
            self._start(job)
            return
        busy = any(s.job is not None for s in self.slots)
        if self.stopping and not busy:
            self._finish()
        elif (not busy and not self.scheduler.paused and self.scheduler.limit_until is None
              and self.scheduler.is_idle(jobs)):
            self._finish()

    def _update_wait_state(self):
        until = self.scheduler.limit_until
        if until is not None and self.clock() < until:
            self._emit_state("limit_wait", until)
        elif self._state and self._state[0] == "limit_wait":
            self._emit_state(*self._resting_state())

    def _emit_scan(self, jobs, errors):
        s = self.scheduler
        shown = []
        for j in jobs:
            if j.key in s.done_this_run:
                j = dataclasses.replace(j, status="done", reason=None)
            elif j.key in s.failed_this_run:
                j = dataclasses.replace(j, status="failed", reason=s.failed_this_run[j.key])
            elif j.key in s.running:
                j = dataclasses.replace(j, status="running", reason=None)
            shown.append(j)
        signature = (tuple((j.key, j.status, j.reason) for j in shown), tuple(errors))
        if signature != self._last_scan:
            self._last_scan = signature
            self._emit("scan", shown, errors)

    def _finish(self, crashed=False):
        if self.finished:
            return
        self.finished = True
        try:
            self.bridge.command("closeTabs", timeout=TIMEOUTS["closeTabs"])
        except BridgeError:
            pass
        s = self.scheduler
        elapsed = format_elapsed(self.clock() - getattr(self, "_t0", self.clock()))
        self._log(f"{'CRASHED' if crashed else 'Finished'}: done {len(s.done_this_run)}, "
                  f"failed {len(s.failed_this_run)}, elapsed {elapsed}", "FAIL" if crashed else "OK")
        self._emit_state("finished")

    # ---- 分頁 ----

    def _cmd(self, op, **kw):
        return self.bridge.command(op, timeout=TIMEOUTS.get(op, 30), **kw)

    def _close_slot(self, slot):
        if slot in self.slots:
            self.slots.remove(slot)
        try:
            self._cmd("closeTab", tabId=slot.tab_id)
        except BridgeError:
            pass

    def _release(self, slot):
        if slot.job is not None:
            self.store.clear(slot.job.key)
        slot.job = None
        slot.stable = None
        slot.followed_up = False
        slot.conv_url = None

    def _needs_user(self, reason):
        self.scheduler.paused = True
        if self._needs_user_reason != reason:
            self._needs_user_reason = reason
            self._log(f"paused, needs user -> {reason}", "WARN")
        self._emit_state("needs_user", reason)

    # ---- 派工作 ----

    def _start(self, job):
        s = self.scheduler
        s.on_started(job.key)
        self.store.mark_running(job.key, str(job.md_path), job.tag)
        self._job_event(job, "running")
        slot = next((x for x in self.slots if x.job is None), None)
        if slot is None:
            try:
                slot = Slot(tab_id=self._cmd("openTab")["tabId"])
            except BridgeError as e:
                s.on_finished(job.key)
                self.store.clear(job.key)
                self._job_event(job, "ready")
                self._needs_user("extension_unreachable" if e.code in ("TIMEOUT", "CANCELLED") else "open_tab_failed")
                return
            self.slots.append(slot)
        slot.job = job
        try:
            images = [{"name": path.name, "mime": mimetypes.guess_type(path.name)[0] or "image/png",
                       "b64": base64.b64encode(path.read_bytes()).decode()} for path in job.images]
        except OSError as e:
            self._fail(slot, "error", f"read image -> {type(e).__name__}")
            return
        now = self.clock()
        try:
            result = self._cmd("submit", tabId=slot.tab_id, prompt=job.prompt, images=images)
        except BridgeError as e:
            s.on_sent(job.key, self.clock())
            self._submit_error(slot, e)
            return
        s.on_sent(job.key, self.clock())
        slot.sent_at = slot.started_at = now
        slot.last_status_at = self.clock()
        slot.after_turn = int(result.get("turnCount", 0))

    def _submit_error(self, slot, e):
        job = slot.job
        self._release(slot)
        self._close_slot(slot)
        if e.code == "LIMIT":
            self._limit(job, str(e))
        elif e.code == "NEEDS_USER":
            self.scheduler.on_finished(job.key)
            self._job_event(job, "ready")
            self._needs_user(str(e) or "needs_user")
        elif e.code in ("TAB_CLOSED", "WRONG_TAB"):
            self._mark_failed(job, "tab_lost", e.code)
            self._needs_user("tab_lost")
        elif e.code == "CANCELLED":
            self.scheduler.on_finished(job.key)
        else:
            self._mark_failed(job, "error", f"submit -> {e.code}")

    def _limit(self, job, message):
        now = self.clock()
        reset = parse_reset_time(message, datetime.fromtimestamp(now))
        self.scheduler.on_limit(job.key, now, reset.timestamp() if reset else None)
        self._job_event(job, "ready")
        self._log(f"{job.tag} -> limit reached, waiting until "
                  f"{datetime.fromtimestamp(self.scheduler.limit_until):%H:%M}", "WARN")
        self._emit_state("limit_wait", self.scheduler.limit_until)

    def _mark_failed(self, job, reason, detail=""):
        self.scheduler.on_failed(job.key, reason)
        self.store.clear(job.key)
        self._job_event(job, "failed", reason)
        self._log(f"{job.tag} -> {reason}" + (f" ({detail})" if detail else ""), "ERROR")
        # 斷路器：額度上限的實際文字沒對到時，每張都會變成 no_image，避免一路刷完整個佇列
        if reason in ("no_image", "refused"):
            self._consecutive_failures += 1
            if self._consecutive_failures >= CONSECUTIVE_FAILURE_LIMIT:
                self._consecutive_failures = 0
                self._needs_user("consecutive_failures")

    def _fail(self, slot, reason, detail="", close=False):
        job = slot.job
        self._release(slot)
        if close:
            self._close_slot(slot)
        self._mark_failed(job, reason, detail)

    # ---- 查狀態 ----

    def _poll(self, slot):
        now = self.clock()
        slot.last_status_at = now
        job = slot.job
        if now - slot.started_at > self.job_timeout:
            self._fail(slot, "timeout", close=True)
            return
        try:
            st = self._cmd("status", tabId=slot.tab_id, afterTurn=slot.after_turn)
        except BridgeError as e:
            if e.code in ("TIMEOUT", "EXPIRED", "CANCELLED"):
                return  # 暫時性，下次再查
            if e.code in ("TAB_CLOSED", "WRONG_TAB"):
                self._fail(slot, "tab_lost", e.code, close=True)
                self._needs_user("tab_lost")
            else:
                self._fail(slot, "error", f"status -> {e.code}", close=True)
            return
        if not isinstance(st, dict):
            return  # 頁面腳本沒回結果（例如注入失敗），當暫時性錯誤，下次再查
        url = st.get("url") or ""
        if "/c/" in url and slot.conv_url is None:
            slot.conv_url = url
            self.store.set_conversation(job.key, url)
        state = st.get("state")
        if state not in ("text", "image"):
            slot.stable = None
        if state == "needs_user":
            self.scheduler.on_finished(job.key)
            self._job_event(job, "ready")
            self._release(slot)
            self._close_slot(slot)
            self._needs_user(st.get("message") or "needs_user")
        elif state == "limit":
            self._release(slot)
            self._close_slot(slot)
            self._limit(job, st.get("message") or "")
        elif state == "refused":
            self._fail(slot, "refused")
        elif state in ("text", "image"):
            if slot.stable != state:
                slot.stable = state
                return
            if state == "image":
                self._collect(slot)
            elif not slot.followed_up:
                self._follow_up(slot)
            else:
                self._fail(slot, "no_image")

    def _follow_up(self, slot):
        try:
            result = self._cmd("followUp", tabId=slot.tab_id, text=self.profile.followup_text)
        except BridgeError as e:
            if e.code == "LIMIT":
                job = slot.job
                self._release(slot)
                self._close_slot(slot)
                self._limit(job, str(e))
            else:
                self._fail(slot, "error", f"followUp -> {e.code}", close=True)
            return
        slot.followed_up = True
        slot.stable = None
        slot.after_turn = int(result.get("turnCount", slot.after_turn))
        slot.last_status_at = self.clock()

    def _collect(self, slot):
        job = slot.job
        try:
            result = self._cmd("fetchImage", tabId=slot.tab_id)
            data = base64.b64decode(result["b64"])
        except (BridgeError, KeyError, ValueError) as e:
            self._fail(slot, "error", f"fetchImage -> {getattr(e, 'code', type(e).__name__)}", close=True)
            return
        if result.get("count", 1) > 1:
            self._log(f"{job.tag} -> {result['count']} images returned, saved the first", "WARN")
        try:
            save_png(data, output_path(job))
        except ValueError:
            self._fail(slot, "error", "image decode failed")
            return
        except OSError as e:
            self._fail(slot, "writeback_failed", f"save -> {type(e).__name__}")
            self._needs_user("writeback_failed")
            return
        try:
            mark_done(job.md_path, job.tag)
        except (OSError, SpecError) as e:
            self._fail(slot, "writeback_failed", f"mark_done -> {type(e).__name__}")
            self._needs_user("writeback_failed")
            return
        elapsed = format_elapsed(self.clock() - slot.started_at)
        self._release(slot)
        self._consecutive_failures = 0
        self.scheduler.on_done(job.key)
        self._job_event(job, "done")
        self._log(f"{job.tag} saved, elapsed {elapsed}", "OK")
