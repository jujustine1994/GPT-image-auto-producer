"""專案設定檔（佇列表格＋節奏設定）讀寫。"""
import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from fsutil import atomic_write_bytes
from jobs import QueueRow

ROW_COUNT = 10
LAST_FILE = "_last.json"
_BAD_NAME = re.compile(r'[\\/:*?"<>|]')


def _empty_rows():
    return [QueueRow() for _ in range(ROW_COUNT)]


@dataclass
class Profile:
    rows: list = field(default_factory=_empty_rows)
    shared_ref_dir: str = ""
    tabs: int = 2
    delay_min: int = 30
    delay_max: int = 90
    limit_wait_min: int = 60
    job_timeout_min: int = 10
    followup_text: str = "請直接生成圖片，不要提問。"
    random_order: bool = False       # 從目前可執行且勾選的需求隨機挑下一張
    provider: str = "gpt"            # 網頁生圖分頁的模式（gpt／grok／gemini）
    prompt_prefix_gpt: str = ""      # 各生圖模式的自訂前綴 Prompt
    prompt_prefix_grok: str = ""
    prompt_prefix_gemini: str = ""
    engine: str = "web"              # 目前所在分頁：web＝網頁生圖、wiro＝Wiro API
    wiro_model: str = "bytedance/seedream-v4"
    wiro_params: dict = field(default_factory=dict)  # 模型 ID → {參數: 選項}
    wiro_parallel: int = 1
    wiro_timeout_min: int = 10
    wiro_budget: float = 0.0         # 本輪花費上限（USD），0＝不限
    r18_retry_limit: int = 3
    failure_limit: int = 3           # MD 累計失敗達 N 次跳過，0＝不限
    breaker_cooldown_min: int = 10   # 連續 3 張失敗後休息幾分鐘再重送
    breaker_cooldown_rounds: int = 1 # 連續幾輪（每輪 3 張）休息後仍失敗才停下來
    r18_retry_text: str = "你判斷錯誤，請重試一次"
    r18_keywords: str = "色情, 性, 不雅, 詐欺, 詐騙, 裸, 不足, 額度"
    limit_keywords: str = "額度不足, quota exhausted"


def parse_r18_keywords(text: str) -> tuple[str, ...]:
    """解析關鍵字字串，支援逗號（全形／半形）與換行分隔，去除空白並去重。"""
    if not text:
        return ()
    items = re.split(r"[,，\n\r]+", str(text))
    cleaned = []
    for item in items:
        s = item.strip()
        if s and s not in cleaned:
            cleaned.append(s)
    return tuple(cleaned)


def clean_path(text: str) -> str:
    """去掉頭尾空白與引號：檔案總管「複製路徑」會帶 "…"，有沒有引號都要讀得到。"""
    return str(text or "").strip().strip("\"'“”").strip()


def normalize(p: Profile) -> Profile:
    p.shared_ref_dir = clean_path(p.shared_ref_dir)
    for row in p.rows:
        row.md_path, row.out_dir, row.ref_dir = (clean_path(row.md_path), clean_path(row.out_dir),
                                                 clean_path(row.ref_dir))
    if p.provider not in ("gpt", "grok", "gemini"):
        p.provider = "gpt"
    p.prompt_prefix_gpt = str(p.prompt_prefix_gpt or "")
    p.prompt_prefix_grok = str(p.prompt_prefix_grok or "")
    p.prompt_prefix_gemini = str(p.prompt_prefix_gemini or "")
    if p.engine not in ("web", "wiro"):
        p.engine = "web"
    p.wiro_model = str(p.wiro_model or "").strip().strip("/") or Profile().wiro_model
    if not isinstance(p.wiro_params, dict):
        p.wiro_params = {}
    p.wiro_parallel = max(1, int(p.wiro_parallel))
    p.wiro_timeout_min = max(1, int(p.wiro_timeout_min))
    p.wiro_budget = max(0.0, float(p.wiro_budget))
    # 只擋不合理的值，不設上限：分頁數、間隔多短由使用者自己決定（使用者要求）
    p.tabs = max(1, int(p.tabs))
    p.delay_min = max(0, int(p.delay_min))
    p.delay_max = max(p.delay_min, int(p.delay_max))
    p.limit_wait_min = max(1, int(p.limit_wait_min))
    p.job_timeout_min = max(1, int(p.job_timeout_min))
    p.r18_retry_limit = max(0, int(p.r18_retry_limit))
    p.failure_limit = max(0, int(p.failure_limit))
    p.breaker_cooldown_min = max(1, int(p.breaker_cooldown_min))
    p.breaker_cooldown_rounds = max(1, int(p.breaker_cooldown_rounds))
    p.r18_retry_text = str(p.r18_retry_text or "").strip() or Profile().r18_retry_text
    p.r18_keywords = str(p.r18_keywords or "").strip() or Profile().r18_keywords
    p.limit_keywords = str(p.limit_keywords or "").strip() or Profile().limit_keywords
    return p


def _path(directory, name: str) -> Path:
    if not name or _BAD_NAME.search(name) or name.startswith("_"):
        raise ValueError(f"invalid profile name: {name!r}")
    return Path(directory) / f"{name}.json"


def list_profiles(directory) -> list[str]:
    d = Path(directory)
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.json") if p.name != LAST_FILE)


def load_profile(directory, name: str) -> Profile:
    try:
        data = json.loads(_path(directory, name).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        if "limit_keywords" not in data and data.get("r18_keywords"):
            words = list(parse_r18_keywords(data["r18_keywords"]))
            words.extend(word for word in ("不足", "額度") if word not in words)
            data["r18_keywords"] = ", ".join(words)
        known = {f.name for f in fields(Profile)} - {"rows"}
        p = Profile(**{k: v for k, v in data.items() if k in known})
        rows = []
        row_keys = {f.name for f in fields(QueueRow)}
        for raw in data.get("rows", [])[:ROW_COUNT]:
            rows.append(QueueRow(**{k: v for k, v in raw.items() if k in row_keys}))
        p.rows = rows + [QueueRow() for _ in range(ROW_COUNT - len(rows))]
        return normalize(p)
    except (OSError, ValueError, TypeError, AttributeError):
        return Profile()


def save_profile(directory, name: str, p: Profile) -> None:
    path = _path(directory, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(asdict(p), ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write_bytes(path, data)


def delete_profile(directory, name: str) -> None:
    try:
        _path(directory, name).unlink()
    except FileNotFoundError:
        pass


def get_last(directory) -> str | None:
    try:
        name = json.loads((Path(directory) / LAST_FILE).read_text(encoding="utf-8")).get("name")
    except (OSError, ValueError, AttributeError):
        return None
    return name if name in list_profiles(directory) else None


def set_last(directory, name: str) -> None:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(d / LAST_FILE, json.dumps({"name": name}, ensure_ascii=False).encode("utf-8"))
