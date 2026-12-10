"""從 ChatGPT 額度上限訊息解析恢復時間。抓不到就回 None，由呼叫端用預設等待。"""
import re
from datetime import datetime, timedelta

_EN_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_ZH_DAYS = "一二三四五六日"


def _relative(text: str):
    t = text.lower()
    hours = re.search(r"(\d+)\s*(?:hours?|hrs?|小時)", t)
    minutes = re.search(r"(\d+)\s*(?:minutes?|mins?|分鐘)", t)
    if not (hours or minutes):
        return None
    if not re.search(r"\bin\b|後|after|wait|等待", t):
        return None
    return timedelta(hours=int(hours.group(1)) if hours else 0,
                     minutes=int(minutes.group(1)) if minutes else 0)


def _clock(text: str):
    """回傳 (hour, minute) 24 小時制，找不到回 None。"""
    m = re.search(r"(凌晨|清晨|早上|上午|中午|下午|傍晚|晚上)?\s*(\d{1,2})[:：](\d{2})\s*([AaPp]\.?[Mm]\.?)?", text)
    if not m:
        return None
    zh, h, mi, ampm = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4)
    pm = (ampm and ampm[0].lower() == "p") or zh in ("下午", "傍晚", "晚上")
    am = (ampm and ampm[0].lower() == "a") or zh in ("凌晨", "清晨", "早上", "上午")
    if pm and h < 12:
        h += 12
    if am and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    return h, mi


def _weekday(text: str):
    t = text.lower()
    for i, name in enumerate(_EN_DAYS):
        if name in t:
            return i
    m = re.search(r"(?:星期|週|周|禮拜)([一二三四五六日天])", text)
    if m:
        ch = "日" if m.group(1) == "天" else m.group(1)
        return _ZH_DAYS.index(ch)
    return None


def parse_reset_time(text: str, now: datetime) -> datetime | None:
    delta = _relative(text)
    if delta:
        return now + delta
    clock = _clock(text)
    if clock:
        at = now.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        return at if at > now else at + timedelta(days=1)
    day = _weekday(text)
    if day is not None:
        ahead = (day - now.weekday()) % 7 or 7
        return (now + timedelta(days=ahead)).replace(hour=0, minute=0, second=0, microsecond=0)
    return None
