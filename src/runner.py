"""背景執行緒：讀佇列 → 派工作給擴充功能 → 收圖存檔 → 寫回 MD。

📖 設計說明：docs/superpowers/specs/2026-10-19-gpt-image-auto-producer-design.md §5–§7
GUI 透過 events queue 接收進度；控制（暫停/繼續/停止）用旗標，下一個 tick 生效。
"""
import base64
import copy
import dataclasses
import mimetypes
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime

from bridge import BridgeError
from chrome import ToolWindows
from failures import clear_failure, record_failure, record_failure_log, record_moderation
from imaging import save_png
from jobs import apply_selection, build_jobs, job_key, output_path
from limits import parse_reset_time
from logger import _write_log, _write_log_header, format_elapsed
from mdspec import SpecError, increment_failure, mark_done
from profiles import parse_r18_keywords
from scheduler import Scheduler

RUN_REASONS = ("no_image", "refused", "refused_r18", "timeout", "tab_lost", "error", "writeback_failed",
               "too_many_refs", "moderation_blocked")
# 被拒回覆含任一個就算 R18 因素（使用者指定）。R18 被擋＝ChatGPT 正常在回應，不算進斷路器
R18_KEYWORDS = ("色情", "性", "不雅", "詐欺", "詐騙", "裸")
R18_RETRY_TEXT = "你判斷錯誤，請重試一次"
R18_RETRY_LIMIT = 3
STABLE_STATES = ("text", "image", "refused", "limit")

CONSECUTIVE_FAILURE_LIMIT = 3
PROMPT_FAILURE_LIMIT = 10  # 連續這麼多張是 prompt 本身的問題（R18 重試後仍沒圖、被審核擋）就停下來讓使用者檢查
INFRA_RETRY_LIMIT = 2      # 分頁遺失／開分頁失敗：先自動重試這麼多次，仍不行才暫停
INFRA_RETRY_WAIT = 30      # 每次自動重試前等幾秒
FAILURE_COOLDOWN = 600  # 連續失敗第一次先休息 10 分鐘再重送（實務上多半是短時間額度用完）
TICK = 2.0
STATUS_EVERY = 5.0
RELOAD_AFTER = 30  # 頁面已回覆（不在生成中）但圖片沒渲染（例如 Grok 縮小視窗）時，每隔這麼多秒重新整理分頁一次
TIMEOUTS = {"reload": 60, "openTab": 60, "submit": 240, "followUp": 120, "status": 20, "fetchImage": 60,
            "closeTab": 30, "closeTabs": 30}


def is_moderation_blocked(reply: str) -> bool:
    """窄規則：僅辨識回覆自述的代碼，或明確輸入／輸出階段審查攔截。"""
    if "moderation_blocked" in reply.lower():
        return True
    text = re.sub(r"[\s*`]+", "", reply)
    text = re.sub(r"(?:沒有|並未|未曾|並非|不是|不會|不曾)(?:遭到|遭|被)?(?:安全系統)?(?:拒絕|攔截|阻擋)", "", text)
    phase = r"(?:輸入|輸出)(?:審查|審核|安全檢查)?階段"
    blocked = r"(?:拒絕|攔截|阻擋)"
    return bool(re.search(r"審查|審核|安全", text)
                and re.search(rf"{phase}.{{0,80}}{blocked}|{blocked}.{{0,80}}{phase}", text))


@dataclass
class Slot:
    tab_id: int
    job: object = None          # Job 或 None（空閒）
    sent_at: float = 0.0
    last_status_at: float = 0.0
    after_turn: int = 0
    followed_up: bool = False
    r18_retries: int = 0
    conv_url: str | None = None
    stable: str | None = None   # 上一次讀到的 text/image，連續兩次相同才採用
    reloaded_at: float = 0.0    # 上次因「圖片遲遲沒出現」重新整理分頁的時間
    started_at: float = 0.0
    task_id: str | None = None  # API 模式（Wiro）的任務 ID；網頁模式不用
    submission: dict | None = None  # 本張首次送出的 prompt／參考圖快照
    turns: list = dataclasses.field(default_factory=list)  # 本張每輪沒出圖／追問的完整回覆
    current_step: str = "initial"                          # initial / followup / r18_retry / fresh_session
    current_sent_text: str | None = None                   # 追問時送出的文字；初次／新對話為 None


class Runner(threading.Thread):
    LOG_TAG = ""                                  # log 標頭補充（API 模式寫模型名）
    USE_FAILURE_BREAKER = True                    # 連續失敗斷路器（網頁版額度用完時頁面不一定認得出來）

    def __init__(self, profile, bridge, events, store, clock=time.time, sleep=time.sleep, windows=None,
                 excluded=(), max_jobs=0):
        super().__init__(daemon=True)
        self.profile = copy.deepcopy(profile)
        self.excluded = frozenset(excluded)  # 狀態清單取消勾選的 job key
        self.max_jobs = max(0, int(max_jobs or 0))  # 本輪最多送出幾張不同的圖，0＝不限（防止燒光額度）
        self._sent_keys: set[str] = set()
        self._quota_logged = False
        self.bridge = bridge
        # 工具視窗由這裡用 Win32 縮小：擴充功能端 state:'minimized' 在 Windows 上實測無效（Civit run_id=35）
        self.windows = windows or ToolWindows()
        self.events = events
        self.store = store
        self.clock = clock
        self.sleep = sleep
        p = self.profile
        self.scheduler = Scheduler(p.tabs, p.delay_min, p.delay_max, p.limit_wait_min)
        self.scheduler.random_order = p.random_order
        self._moderation_attempted: set[str] = set()
        self._moderation_pending: dict = {}  # key → (原始 Job, submission, started_at, prior_turns)
        self.job_timeout = p.job_timeout_min * 60
        self.slots: list[Slot] = []
        self.stopping = False
        self.finished = False
        self._last_scan = None
        self._state = None
        self._needs_user_reason = None
        self._consecutive_failures = 0
        self._failure_streak: list[str] = []  # 這一串連續失敗的 job key，冷卻後重送
        self._cooldown_rounds = 0             # 已連續休息幾輪還沒成功過一張，達設定輪數再連續失敗就停下來
        self._cooldown_until: float | None = None
        self._prompt_failures = 0             # 連續幾張是 prompt 本身失敗（不計入額度斷路器），成功或使用者按繼續歸零
        self._infra_retries = 0               # 分頁遺失／開分頁失敗已自動重試幾次，成功一張或按繼續歸零
        self._lock = threading.Lock()
        self._pending_controls = []

    # ---- 控制（GUI 執行緒呼叫） ----

    def pause(self):
        self._control("pause")

    def resume(self, profile=None, excluded=None, max_jobs=None):
        """繼續；帶 profile 時先套用暫停期間改的設定（節奏、補送文字、佇列、勾選、張數上限）。"""
        if profile is None:
            self._control("resume")
        else:
            self._control(("resume", copy.deepcopy(profile), frozenset(excluded or ()),
                           self.max_jobs if max_jobs is None else max(0, int(max_jobs))))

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
            if isinstance(c, tuple):  # ("resume", 新設定, 取消勾選, 張數上限)
                self._apply_profile(c[1])
                self.excluded, self.max_jobs = c[2], c[3]
                c = c[0]
            if c == "pause":
                self.scheduler.paused = True
                self._emit_state("paused")
            elif c == "resume":
                self.scheduler.paused = False
                self._needs_user_reason = None
                self._cooldown_rounds = 0  # 使用者確認過了，下一串連續失敗重新計算冷卻輪數
                self._prompt_failures = 0
                self._infra_retries = 0
                self._emit_state("running")
            elif c == "stop":
                self.stopping = True
                self.scheduler.paused = True
                self._emit_state("stopping")
            elif c == "resume_limit":
                self.scheduler.resume_now()
                self._cooldown_until = None
                self._emit_state(*self._resting_state())

    def _apply_profile(self, p):
        self.profile = p
        s = self.scheduler
        s.tabs, s.delay_min, s.delay_max = p.tabs, p.delay_min, p.delay_max
        s.random_order = p.random_order
        s.limit_wait = p.limit_wait_min * 60
        self.job_timeout = p.job_timeout_min * 60
        # 分頁數調小：多出來的閒置分頁關掉；正在產圖的分頁留著，產完就不再派新工作（scheduler.tabs 擋住）
        idle = [x for x in self.slots if x.job is None]
        extra = min(len(idle), max(0, len(self.slots) - p.tabs))
        for slot in idle[len(idle) - extra:]:  # 從後開的關起
            self._close_slot(slot)
        self._log(f"settings updated | tabs={p.tabs} delay={p.delay_min}-{p.delay_max}s "
                  f"limit_wait={p.limit_wait_min}m timeout={p.job_timeout_min}m")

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
        _write_log_header(f"Run{self.LOG_TAG} | {rows} rows | tabs={p.tabs} delay={p.delay_min}-{p.delay_max}s "
                          f"limit_wait={p.limit_wait_min}m timeout={p.job_timeout_min}m")
        self._handle_stale()
        # 上次工具異常結束時留下的工具視窗，開始前先收掉（只收擴充功能記錄為工具自己開的）
        self._close_all_tabs()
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
        jobs, errors = build_jobs(self.profile.rows, self.profile.shared_ref_dir, self.profile.failure_limit,
                                  self.failure_provider)
        jobs = apply_selection(jobs, self.excluded)
        self._emit_scan(jobs, errors)
        self._update_wait_state()
        eligible_keys = {j.key for j in jobs if j.status == "ready"}
        self._moderation_pending = {k: v for k, v in self._moderation_pending.items() if k in eligible_keys}
        job = self.scheduler.next_job(jobs, self.clock(), priority_keys=self._moderation_pending)
        if job is not None and self._quota_reached(job):
            job = None
        if job is not None and not self.stopping:
            self._start(job)
            return
        busy = any(s.job is not None for s in self.slots)
        if (self.stopping or (self._quota_reached() and not self._moderation_pending)) and not busy:
            self._finish()
        elif (not busy and not self.scheduler.paused and self.scheduler.limit_until is None
              and self.scheduler.is_idle(jobs)):
            self._finish()

    def _quota_reached(self, job=None) -> bool:
        """已送滿本輪張數上限；同一張重送（額度等待、冷卻）不重複計。"""
        if not self.max_jobs or (job is not None and job.key in self._sent_keys):
            return False
        reached = len(self._sent_keys) >= self.max_jobs
        if reached and not self._quota_logged:
            self._quota_logged = True
            self._log(f"run limit reached: {self.max_jobs} image(s) sent, finishing in-flight ones")
        return reached

    def _count_sent(self, key):
        self._sent_keys.add(key)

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
                reason = s.failed_this_run[j.key]
                j = dataclasses.replace(j, status="skipped" if reason == "moderation_blocked" else "failed", reason=reason)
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
        self._close_all_tabs()
        s = self.scheduler
        elapsed = format_elapsed(self.clock() - getattr(self, "_t0", self.clock()))
        self._log(f"{'CRASHED' if crashed else 'Finished'}: done {len(s.done_this_run)}, "
                  f"failed {len(s.failed_this_run)}, elapsed {elapsed}", "FAIL" if crashed else "OK")
        self._emit_state("finished")

    # ---- 分頁 ----

    @property
    def failure_provider(self) -> str:
        """失敗次數記在哪個模式的欄位（網頁版＝目前模式；Wiro 覆寫成 gpt 沿用舊欄位）。"""
        return self.profile.provider

    def _cmd(self, op, **kw):
        return self.bridge.command(op, timeout=TIMEOUTS.get(op, 30), **kw)

    def _handle_stale(self):
        stale = self.store.stale()
        if stale:
            self._log(f"{len(stale)} job(s) were running when the app last closed; they will be redone", "WARN")
            self.store.clear_all_running()

    def _close_all_tabs(self):
        try:
            self._cmd("closeTabs")
        except BridgeError:
            pass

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
        slot.r18_retries = 0
        slot.conv_url = None
        slot.reloaded_at = 0.0
        slot.submission = None
        slot.turns = []
        slot.current_step = "initial"
        slot.current_sent_text = None

    def _record_turn(self, slot, state, reply):
        slot.turns.append({
            "step": slot.current_step,
            "sent_text": slot.current_sent_text,
            "state": state,
            "reply": reply,
            "conversation_url": slot.conv_url,
        })

    def _needs_user(self, reason):
        self.scheduler.paused = True
        if self._needs_user_reason != reason:
            self._needs_user_reason = reason
            self._log(f"paused, needs user -> {reason}", "WARN")
        self._emit_state("needs_user", reason)

    def _infra_problem(self, reason):
        """分頁遺失、開分頁失敗多半是暫時的：先等一下自動重試，連續超過上限才暫停。"""
        self._infra_retries += 1
        if self._infra_retries <= INFRA_RETRY_LIMIT:
            s = self.scheduler
            s.next_send_at = max(s.next_send_at, self.clock() + INFRA_RETRY_WAIT)
            self._log(f"{reason} -> auto retry {self._infra_retries}/{INFRA_RETRY_LIMIT} "
                      f"in {INFRA_RETRY_WAIT}s", "WARN")
            return
        self._needs_user(reason)

    # ---- 派工作 ----

    def _start(self, job):
        retry = self._moderation_pending.pop(job.key, None)
        if retry is not None:
            job, submission, started_at, prior_turns = retry
            if self.clock() - started_at > self.job_timeout:
                self._mark_failed(job, "timeout", turns=prior_turns)
                return
        s = self.scheduler
        s.on_started(job.key)
        self.store.mark_running(job.key, str(job.md_path), job.tag)
        self._job_event(job, "running")
        slot = next((x for x in self.slots if x.job is None), None)
        if slot is None:
            try:
                slot = Slot(tab_id=self.windows.track(lambda: self._cmd("openTab", provider=self.profile.provider))["tabId"])
            except BridgeError as e:
                if retry is not None:
                    self._moderation_pending[job.key] = retry
                s.on_finished(job.key)
                self.store.clear(job.key)
                self._job_event(job, "ready")
                self._infra_problem("extension_unreachable" if e.code in ("TIMEOUT", "CANCELLED") else "open_tab_failed")
                return
            self.slots.append(slot)
        slot.job = job
        if retry is not None:
            slot.turns = list(prior_turns)
            slot.current_step = "fresh_session"
            slot.current_sent_text = None
        try:
            images = retry[1]["images"] if retry else [{"name": path.name, "mime": mimetypes.guess_type(path.name)[0] or "image/png",
                       "b64": base64.b64encode(path.read_bytes()).decode()} for path in job.images]
        except OSError as e:
            self._fail(slot, "error", f"read image -> {type(e).__name__}")
            return
        now = self.clock()
        prefix = getattr(self.profile, f"prompt_prefix_{self.profile.provider}", "").strip()
        prompt_text = f"{prefix}\n{job.prompt}".strip() if prefix else job.prompt
        slot.submission = submission if retry else {"prompt": prompt_text, "images": images}
        try:
            result = self._cmd("submit", tabId=slot.tab_id,
                               limitKeywords=list(parse_r18_keywords(self.profile.limit_keywords)), **slot.submission)
        except BridgeError as e:
            s.on_sent(job.key, self.clock())
            self._submit_error(slot, e)
            if retry is not None and e.code in ("LIMIT", "NEEDS_USER", "CANCELLED"):
                self._moderation_pending[job.key] = retry
            return
        finally:
            self.windows.minimize()  # submit 會導航，Chrome 可能把視窗還原
        s.on_sent(job.key, self.clock())
        slot.sent_at = now
        slot.started_at = started_at if retry else now
        slot.last_status_at = self.clock()
        slot.after_turn = int(result.get("turnCount", 0))
        self._count_sent(job.key)

    def _submit_error(self, slot, e):
        job = slot.job
        turns = list(slot.turns)
        conv_url = slot.conv_url
        self._release(slot)
        self._close_slot(slot)
        if e.code == "LIMIT":
            self._limit(job, str(e))
        elif e.code == "NEEDS_USER":
            self.scheduler.on_finished(job.key)
            self._job_event(job, "ready")
            self._needs_user(str(e) or "needs_user")
        elif e.code in ("TAB_CLOSED", "WRONG_TAB"):
            self._mark_failed(job, "tab_lost", e.code, turns=turns, conv_url=conv_url)
            self._infra_problem("tab_lost")
        elif e.code == "CANCELLED":
            self.scheduler.on_finished(job.key)
        elif e.code == "UPLOAD_FAILED":
            self._mark_failed(job, "error", f"submit -> {e.code}: {str(e)[:600]}", turns=turns, conv_url=conv_url)
        else:
            self._mark_failed(job, "error", f"submit -> {e.code}", turns=turns, conv_url=conv_url)

    def _limit(self, job, message):
        now = self.clock()
        reset = parse_reset_time(message, datetime.fromtimestamp(now))
        self.scheduler.on_limit(job.key, now, reset.timestamp() if reset else None)
        self._job_event(job, "ready")
        self._log(f"{job.tag} -> limit reached, waiting until "
                  f"{datetime.fromtimestamp(self.scheduler.limit_until):%H:%M}", "WARN")
        self._emit_state("limit_wait", self.scheduler.limit_until)

    def _mark_failed(self, job, reason, detail="", reply="", prompt_specific=False, turns=(), conv_url=None):
        self.scheduler.on_failed(job.key, reason)
        self.store.clear(job.key)
        self._job_event(job, "skipped" if reason == "moderation_blocked" else "failed", reason)
        self._log(f"{job.tag} -> {reason}" + (f" ({detail})" if detail else ""), "ERROR")
        if reason in ("refused", "refused_r18", "moderation_blocked", "no_image", "timeout", "tab_lost", "error"):
            try:
                count = increment_failure(job.md_path, job.tag, self.failure_provider)
                self._log(f"{job.tag} failure count={count}")
            except (OSError, UnicodeError, SpecError) as e:
                self._log(f"failure count write failed -> {type(e).__name__}", "ERROR")
                self._needs_user("failure_count_write_failed")
        # MD 只寫次數；原因另外記在輸出資料夾的 _失敗清單.md，完整過程追加至 _失敗紀錄.jsonl
        try:
            record_failure(job.out_dir, job.md_path.name, job.tag, reason, reply,
                           datetime.fromtimestamp(self.clock()))
        except OSError as e:
            self._log(f"failure list write failed -> {type(e).__name__}", "WARN")
        log_turns = list(turns)
        if not log_turns and reply:
            log_turns.append({
                "step": "initial",
                "sent_text": None,
                "state": reason,
                "reply": reply,
                "conversation_url": conv_url,
            })
        try:
            record_failure_log(job.out_dir, job.md_path, job.tag, self.profile.provider,
                               "failed", reason, conv_url, log_turns,
                               datetime.fromtimestamp(self.clock()))
        except OSError as e:
            self._log(f"failure log write failed -> {type(e).__name__}", "WARN")
        # 斷路器：額度上限的實際文字沒對到時，每張都會變成 no_image，避免一路刷完整個佇列。
        # R18 被擋證明 ChatGPT 正常在回應、不是額度問題，所以不算、還把計數歸零
        if reason in ("refused_r18", "moderation_blocked") or (reason == "no_image" and prompt_specific):
            self._consecutive_failures = 0
            self._failure_streak = []
            self._prompt_failures += 1
            if self._prompt_failures >= PROMPT_FAILURE_LIMIT:
                self._log(f"{self._prompt_failures} consecutive prompt failures, please check the prompts", "WARN")
                self._prompt_failures = 0
                self._needs_user("consecutive_prompt_failures")
        elif reason in ("no_image", "refused") and self.USE_FAILURE_BREAKER:
            now = self.clock()
            if self._cooldown_until is not None and now < self._cooldown_until:
                # 冷卻期間才回來的失敗（多分頁送出得早）也一樣是額度問題，一起重送，不計數
                self.scheduler.failed_this_run.pop(job.key, None)
                return
            self._consecutive_failures += 1
            self._failure_streak.append(job.key)
            if self._consecutive_failures >= CONSECUTIVE_FAILURE_LIMIT:
                self._consecutive_failures = 0
                streak, self._failure_streak = self._failure_streak, []
                if self._cooldown_rounds >= self.breaker_cooldown_rounds:
                    self._needs_user("consecutive_failures")
                else:
                    self._failure_cooldown(streak, now)

    def _failure_cooldown(self, keys, now):
        """斷路器跳：當作額度用完，休息後重送這串失敗的。連續休息達設定輪數仍失敗才交給使用者。"""
        self._cooldown_rounds += 1
        self._cooldown_until = now + self.breaker_cooldown_min * 60
        for k in keys:
            self.scheduler.failed_this_run.pop(k, None)
        s = self.scheduler
        s.limit_until = max(s.limit_until or 0, self._cooldown_until)
        self._log(f"{len(keys)} consecutive failures -> cooling down {self.breaker_cooldown_min}m "
                  f"(round {self._cooldown_rounds}/{self.breaker_cooldown_rounds}) until "
                  f"{datetime.fromtimestamp(s.limit_until):%H:%M}, then resend them", "WARN")
        self._emit_state("limit_wait", s.limit_until)

    def _fail(self, slot, reason, detail="", close=False, reply="", prompt_specific=False):
        job = slot.job
        turns = list(slot.turns)
        conv_url = slot.conv_url
        self._release(slot)
        if close:
            self._close_slot(slot)
        self._mark_failed(job, reason, detail, reply, prompt_specific, turns=turns, conv_url=conv_url)

    # ---- 查狀態 ----

    def _poll(self, slot):
        now = self.clock()
        slot.last_status_at = now
        job = slot.job
        if now - slot.started_at > self.job_timeout:
            self._fail(slot, "timeout", close=True)
            return
        try:
            st = self._cmd("status", tabId=slot.tab_id, afterTurn=slot.after_turn,
                           limitKeywords=list(parse_r18_keywords(self.profile.limit_keywords)))
        except BridgeError as e:
            if e.code in ("TIMEOUT", "EXPIRED", "CANCELLED"):
                return  # 暫時性，下次再查
            if e.code in ("TAB_CLOSED", "WRONG_TAB"):
                self._fail(slot, "tab_lost", e.code, close=True)
                self._infra_problem("tab_lost")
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
        if st.get("waitingImage") and now - max(slot.sent_at, slot.reloaded_at) >= RELOAD_AFTER:
            slot.reloaded_at = now
            self._log(f"{job.tag} -> image not rendered yet, reloading tab")
            try:
                self._cmd("reload", tabId=slot.tab_id)
            except BridgeError as e:
                self._log(f"{job.tag} reload failed -> {e.code}", "WARN")
            return
        # 結果類狀態都要連續兩次一樣才採用（相隔 STATUS_EVERY 秒），避免讀到中途或改版後標示不準的畫面
        if state not in STABLE_STATES:
            slot.stable = None
        elif slot.stable != state:
            slot.stable = state
            return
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
        elif (state in ("refused", "text") and self.profile.provider == "gpt"
              and is_moderation_blocked(st.get("reply") or "")):
            full_reply = st.get("reply") or ""
            self._record_turn(slot, "moderation_blocked", full_reply)
            self._moderation_blocked(slot, full_reply)
        elif state == "refused":
            full_reply = st.get("reply") or ""
            self._record_turn(slot, "refused", full_reply)
            reply = full_reply[:300]  # 一般 R18 分類保留既有節錄範圍
            reason = "refused_r18" if any(k in reply for k in self.r18_keywords) else "refused"
            if reason == "refused_r18" and slot.r18_retries < self.r18_retry_limit:
                slot.r18_retries += 1
                self._log(f"{job.tag} -> R18 retry {slot.r18_retries}/{self.r18_retry_limit}", "WARN")
                self._follow_up(slot, self.r18_retry_text, step="r18_retry")
                return
            self._fail(slot, reason, reply=full_reply)
        elif state in ("text", "image"):
            if state == "image":
                self._collect(slot)
            elif not slot.followed_up:
                self._record_turn(slot, "text", st.get("reply") or "")
                self._follow_up(slot, step="followup")
            else:
                full_reply = st.get("reply") or ""
                self._record_turn(slot, "text", full_reply)
                # R18 重試過＝ChatGPT 有在回應，沒圖是這張 prompt 的問題，不是額度
                self._fail(slot, "no_image", reply=full_reply, prompt_specific=slot.r18_retries > 0)

    def _moderation_blocked(self, slot, reply):
        job = slot.job
        repeated = job.key in self._moderation_attempted
        try:
            record_moderation(job.out_dir, job.md_path, job.tag, self.profile.provider,
                              2 if repeated else 1, reply, slot.conv_url,
                              datetime.fromtimestamp(self.clock()))
        except OSError as e:
            self._log(f"moderation record write failed -> {type(e).__name__}", "WARN")
        if repeated:
            self._log(f"{job.tag} -> moderation blocked again, skipping", "WARN")
            self._fail(slot, "moderation_blocked", close=True, reply=reply)
            return
        self._moderation_attempted.add(job.key)
        self._moderation_pending[job.key] = (copy.deepcopy(job), slot.submission, slot.started_at, list(slot.turns))
        self._release(slot)
        self._close_slot(slot)
        self.scheduler.on_finished(job.key)
        self._job_event(job, "ready")
        self._log(f"{job.tag} -> moderation blocked, retry once in a fresh session", "WARN")

    @property
    def breaker_cooldown_min(self) -> int:
        return getattr(self.profile, "breaker_cooldown_min", FAILURE_COOLDOWN // 60)

    @property
    def breaker_cooldown_rounds(self) -> int:
        return getattr(self.profile, "breaker_cooldown_rounds", 1)

    @property
    def r18_retry_limit(self) -> int:
        return getattr(self.profile, "r18_retry_limit", R18_RETRY_LIMIT)

    @property
    def r18_retry_text(self) -> str:
        return getattr(self.profile, "r18_retry_text", R18_RETRY_TEXT)

    @property
    def r18_keywords(self) -> tuple[str, ...]:
        raw = getattr(self.profile, "r18_keywords", None)
        if raw:
            parsed = parse_r18_keywords(raw)
            if parsed:
                return parsed
        return R18_KEYWORDS

    def _follow_up(self, slot, text=None, step="followup"):
        sent_text = self.profile.followup_text if text is None else text
        try:
            result = self._cmd("followUp", tabId=slot.tab_id, text=sent_text)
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
        slot.current_step = step
        slot.current_sent_text = sent_text
        slot.stable = None
        slot.after_turn = int(result.get("turnCount", slot.after_turn))
        slot.last_status_at = self.clock()

    def _collect(self, slot):
        job = slot.job
        try:
            result = self._cmd("fetchImage", tabId=slot.tab_id)
            images = result.get("images")
            if images is None:
                images = [result]
            if not images:
                raise ValueError("empty image list")
            data = [base64.b64decode(image["b64"], validate=True) for image in images]
        except (BridgeError, KeyError, ValueError) as e:
            self._fail(slot, "error", f"fetchImage -> {getattr(e, 'code', type(e).__name__)}", close=True)
            return
        self._save_result(slot, data, result.get("count", 1))

    def _save_result(self, slot, data, count=1):
        """存 PNG → 寫回 MD「已處理」→ 標完成。網頁與 API 模式共用。"""
        job = slot.job
        images = data if isinstance(data, list) else [data]
        if count > len(images):
            self._log(f"{job.tag} -> {count} images returned, saved the first", "WARN")
        saved_paths = []
        try:
            for image in images:
                saved_paths.append(save_png(image, output_path(job)))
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
        prior_turns = list(slot.turns)
        if prior_turns:
            prior_turns.append({
                "step": slot.current_step,
                "sent_text": slot.current_sent_text,
                "state": "image",
                "reply": "",
                "conversation_url": slot.conv_url,
            })
            try:
                record_failure_log(job.out_dir, job.md_path, job.tag, self.profile.provider,
                                   "done", None, slot.conv_url, prior_turns,
                                   datetime.fromtimestamp(self.clock()))
            except OSError as e:
                self._log(f"failure log write failed -> {type(e).__name__}", "WARN")
        self._release(slot)
        self._consecutive_failures = 0
        self._failure_streak = []
        self._cooldown_rounds = 0
        self._cooldown_until = None
        self._prompt_failures = 0
        self._infra_retries = 0
        self.scheduler.on_done(job.key)
        self._job_event(job, "done")
        filenames = ", ".join(path.name for path in saved_paths)
        self._log(f"{job.tag} saved as {filenames}, elapsed {elapsed}", "OK")
        try:
            clear_failure(job.out_dir, job.md_path.name, job.tag)  # 以前失敗過、這次成功了
        except OSError as e:
            self._log(f"failure list update failed -> {type(e).__name__}", "WARN")
