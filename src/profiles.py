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


def normalize(p: Profile) -> Profile:
    # 只擋不合理的值，不設上限：分頁數、間隔多短由使用者自己決定（使用者要求）
    p.tabs = max(1, int(p.tabs))
    p.delay_min = max(0, int(p.delay_min))
    p.delay_max = max(p.delay_min, int(p.delay_max))
    p.limit_wait_min = max(1, int(p.limit_wait_min))
    p.job_timeout_min = max(1, int(p.job_timeout_min))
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
