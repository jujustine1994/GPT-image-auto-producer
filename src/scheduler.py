"""排程狀態機：挑下一張、送出間隔閘門、額度上限暫停、本輪完成/失敗集合。

純邏輯、不碰 I/O，時間一律由呼叫端傳入（epoch 秒），方便測試。
"""
import random

from jobs import READY

LIMIT_RESET_BUFFER = 120  # 恢復時間另加 2 分鐘緩衝


class Scheduler:
    def __init__(self, tabs: int, delay_min: float, delay_max: float, limit_wait_min: float,
                 rng: random.Random | None = None):
        self.tabs = tabs
        self.delay_min = delay_min
        self.delay_max = delay_max
        self.limit_wait = limit_wait_min * 60
        self.rng = rng or random.Random()
        self.running: set[str] = set()
        self.done_this_run: set[str] = set()
        self.failed_this_run: dict[str, str] = {}
        self.paused = False
        self.limit_until: float | None = None
        self.next_send_at = 0.0
        self.random_order = False

    def _eligible(self, job) -> bool:
        k = job.key
        return (job.status == READY and k not in self.running
                and k not in self.failed_this_run and k not in self.done_this_run)

    def next_job(self, jobs, now: float, priority_keys=()):
        if self.limit_until is not None:
            if now < self.limit_until:
                return None
            self.limit_until = None
        if self.paused or len(self.running) >= self.tabs or now < self.next_send_at:
            return None
        candidates = [j for j in jobs if self._eligible(j)]
        priority = [j for j in candidates if j.key in priority_keys]
        candidates = priority or candidates
        if not candidates:
            return None
        return self.rng.choice(candidates) if self.random_order else candidates[0]

    def on_started(self, key: str) -> None:
        self.running.add(key)

    def on_sent(self, key: str, now: float) -> None:
        self.next_send_at = now + self.rng.uniform(self.delay_min, self.delay_max)

    def on_finished(self, key: str) -> None:
        """釋放分頁但不記結果（退回可派狀態，例如需要使用者處理）。"""
        self.running.discard(key)

    def on_done(self, key: str) -> None:
        self.running.discard(key)
        self.done_this_run.add(key)

    def on_failed(self, key: str, reason: str) -> None:
        self.running.discard(key)
        self.failed_this_run[key] = reason

    def on_limit(self, key: str, now: float, reset_at: float | None) -> None:
        self.running.discard(key)
        self.limit_until = (reset_at + LIMIT_RESET_BUFFER) if reset_at else now + self.limit_wait

    def resume_now(self) -> None:
        self.limit_until = None

    def is_idle(self, jobs) -> bool:
        return not self.running and not any(self._eligible(j) for j in jobs)
