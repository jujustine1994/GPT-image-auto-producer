"""單次預約的本機開始時間；不建立系統排程或自動恢復預約。"""
import re
from datetime import datetime, timedelta


def resolve_start_time(mode: str, delay: str, clock: str, now: datetime) -> datetime | None:
    if mode == "now":
        return None
    if mode == "delay":
        text = delay.strip()
        if not re.fullmatch(r"[0-9]+", text) or int(text) < 1:
            raise ValueError("倒數時間請輸入大於 0 的整數分鐘。")
        try:
            return now + timedelta(minutes=int(text))
        except OverflowError:
            raise ValueError("倒數時間太長，請縮短分鐘數。") from None
    if mode == "clock":
        match = re.fullmatch(r"([0-9]{2}):?([0-9]{2})", clock.strip())
        if not match:
            raise ValueError("指定時間請用 HH:MM 或 HHMM，例如 03:00 或 0300。")
        hour, minute = map(int, match.groups())
        if hour > 23 or minute > 59:
            raise ValueError("時間範圍為 00:00～23:59。")
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return target + timedelta(days=1) if target <= now else target
    raise ValueError("請選擇有效的執行方式。")
