"""Wiro API 模式的執行緒：沿用 Runner 的佇列、勾選、暫停／停止、存檔寫回與失敗清單，
只把「開分頁送 prompt、讀網頁狀態、抓圖」換成 Wiro 的 Run → Task/Detail → 下載。

📖 設計說明：docs/ARCHITECTURE.md「Wiro API 模式」
"""
import copy
import mimetypes
import time

from runner import Runner, Slot
from wiro import WiroError, max_refs, task_cost, task_outcome

RETRY_WAIT = 0       # 併發／頻率上限：limit_until = now + RETRY_WAIT + LIMIT_RESET_BUFFER（約 2 分鐘）再送
TASK_PREFIX = "wiro:"  # store 的 conversation_url 欄位存任務 ID，工具中途被關也能接回、不重複付費


class _NoWindows:
    """API 模式沒有 Chrome 視窗要縮小。"""

    def track(self, action):
        return action()

    def minimize(self):
        pass


def api_profile(profile):
    """Wiro 分頁的設定換成 Runner 用的欄位：同時跑幾張＝分頁數，不用隨機間隔。"""
    p = copy.deepcopy(profile)
    p.tabs = p.wiro_parallel
    p.delay_min = p.delay_max = 0
    p.job_timeout_min = p.wiro_timeout_min
    return p


class WiroRunner(Runner):
    # Wiro 不重試（使用者指定）：失敗就記失敗清單、跑下一張。額度問題 API 會明講（96／97），不需要斷路器
    USE_FAILURE_BREAKER = False
    failure_provider = "gpt"  # API 模式沿用「失敗次數」欄位，不分網頁模型

    def __init__(self, profile, client, events, store, clock=time.time, sleep=time.sleep, excluded=(),
                 max_jobs=0):
        super().__init__(api_profile(profile), None, events, store, clock=clock, sleep=sleep,
                         windows=_NoWindows(), excluded=excluded, max_jobs=max_jobs)
        self.client = client
        self.LOG_TAG = f" | wiro {client.model}"
        self.spent = 0.0
        self._recover: dict[str, str] = {}  # job key → 上次沒收完的任務 ID

    def _apply_profile(self, p):
        super()._apply_profile(api_profile(p))

    def _handle_stale(self):
        convs = self.store.stale_conversations()
        self._recover = {k: v[len(TASK_PREFIX):] for k, v in convs.items() if v.startswith(TASK_PREFIX)}
        if self._recover:
            self._log(f"{len(self._recover)} wiro task(s) from last session will be collected, not resent", "WARN")
        super()._handle_stale()

    # 沒有分頁要開關
    def _close_all_tabs(self):
        pass

    def _close_slot(self, slot):
        if slot in self.slots:
            self.slots.remove(slot)

    # ---- 送出 ----

    def _start(self, job):
        s = self.scheduler
        budget = self.profile.wiro_budget
        if budget and self.spent >= budget:
            self._needs_user("wiro_budget")
            return
        s.on_started(job.key)
        self.store.mark_running(job.key, str(job.md_path), job.tag)
        self._job_event(job, "running")
        slot = Slot(tab_id=0, job=job)
        self.slots.append(slot)
        now = self.clock()
        task_id = self._recover.pop(job.key, None)
        if task_id is None:
            limit = max_refs(self.client.model)
            if limit is not None and len(job.images) > limit:
                self._fail(slot, "too_many_refs", f"{len(job.images)} > {limit}", close=True)
                return
            try:
                images = [(path.name, mimetypes.guess_type(path.name)[0] or "image/png", path.read_bytes())
                          for path in job.images]
            except OSError as e:
                self._fail(slot, "error", f"read image -> {type(e).__name__}", close=True)
                return
            try:
                task_id = self.client.run(job.prompt, images)
            except WiroError as e:
                s.on_sent(job.key, self.clock())
                self._submit_error(slot, e)
                return
        s.on_sent(job.key, self.clock())
        self._count_sent(job.key)
        slot.task_id = task_id
        self.store.set_conversation(job.key, TASK_PREFIX + task_id)
        slot.sent_at = slot.started_at = now
        slot.last_status_at = self.clock()

    def _submit_error(self, slot, e):
        job = slot.job
        self._release(slot)
        self._close_slot(slot)
        if e.code in ("CONCURRENCY", "RATE", "NETWORK"):
            # 同時跑太多／太頻繁／網路斷：這張退回待跑，約 2 分鐘後再送
            now = self.clock()
            self.scheduler.on_limit(job.key, now, now + RETRY_WAIT)
            self._job_event(job, "ready")
            self._log(f"{job.tag} -> wiro {e}, retry after "
                      f"{time.strftime('%H:%M', time.localtime(self.scheduler.limit_until))}", "WARN")
            self._emit_state("limit_wait", self.scheduler.limit_until)
        elif e.code in ("AUTH", "BALANCE"):
            self.scheduler.on_finished(job.key)
            self._job_event(job, "ready")
            self._needs_user("wiro_auth" if e.code == "AUTH" else "wiro_balance")
        else:
            self._mark_failed(job, "error", f"wiro run -> {e}")

    # ---- 查進度 ----

    def _poll(self, slot):
        now = self.clock()
        slot.last_status_at = now
        if now - slot.started_at > self.job_timeout:
            self.client.kill(slot.task_id)
            self._fail(slot, "timeout", close=True)
            return
        try:
            task = self.client.detail(slot.task_id)
        except WiroError as e:
            if e.code == "AUTH":
                self._needs_user("wiro_auth")
            return  # 其他都當暫時性，下次再查；真的卡住由單張逾時收尾
        state, info = task_outcome(task)
        if state == "running":
            return
        cost = task_cost(task) if state == "image" else 0.0  # 失敗不收費
        if cost:
            self.spent += cost
            self._emit("cost", self.spent)
        if state == "image":
            try:
                data = self.client.download(info[0])
            except WiroError as e:
                self._fail(slot, "error", f"wiro download -> {e}", close=True)
                return
            self._save_result(slot, data, len(info))
            self._close_slot(slot)
            return
        self._fail(slot, state, f"wiro task -> {state}", close=True, reply=info or "")

    def _follow_up(self, slot, text=None):  # API 沒有對話可以補送
        self._fail(slot, "no_image", close=True)

    def _finish(self, crashed=False):
        if not self.finished:
            self._log(f"wiro spent ${self.spent:.4f}")
        super()._finish(crashed)
