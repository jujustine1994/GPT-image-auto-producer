"""生圖需求 MD 解析與「已處理」寫回。

📖 設計說明：docs/superpowers/specs/2026-10-19-gpt-image-auto-producer-design.md §4
"""
import re
from dataclasses import dataclass
from pathlib import Path

from fsutil import atomic_write_bytes

# ---- 資料常數（會拿去跟檔案內容比對，不可翻譯） ----
FIELD_CAST = "參考圖片"
FIELD_BASE = "底圖"
FIELD_DONE = "已處理"
FIELD_STATUS = "狀態"
FIELD_FAILURES = "失敗次數"          # GPT（舊檔相容）；Wiro API 也用這個
# 各生圖模式各記各的累計失敗次數；省略或留空＝0
FAILURE_FIELDS = {"gpt": FIELD_FAILURES, "grok": "Grok失敗次數", "gemini": "Gemini失敗次數"}
VALUE_NONE = "無"
VALUE_TBD = "待填"
VALUE_TRUE = "true"
STATUS_PENDING_REVIEW = "待審"

MD_REASONS = ("processed", "pending_review", "empty_prompt", "cast_tbd", "failure_limit")

_FIELD_RE = re.compile(r"^- ([^：\s][^：]*)：(.*)$")
_GRADE_RE = re.compile(r"\s*(（[^）]*）|★.*)$")
_FENCE_OPEN = "```prompt"
_FENCE_CLOSE = "```"


class SpecError(Exception):
    pass


@dataclass(frozen=True)
class Section:
    tag: str
    fields: dict
    prompt: str
    cast: list | None
    cast_tbd: bool
    base: str | None
    done: bool
    line_no: int


# ---- 解析 ----

def _scan(lines):
    """逐行標記 (index, kind, payload)：kind ∈ heading/field/fence_open/fence_close/prompt/other。

    prompt 圍欄內的行一律是 prompt，不會被當成標題或欄位。
    """
    in_fence = False
    for i, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        if in_fence:
            if line.strip() == _FENCE_CLOSE:
                in_fence = False
                yield i, "fence_close", None
            else:
                yield i, "prompt", line
            continue
        if line.strip() == _FENCE_OPEN:
            in_fence = True
            yield i, "fence_open", None
        elif line.startswith("### "):
            yield i, "heading", _GRADE_RE.sub("", line[4:]).strip()
        else:
            m = _FIELD_RE.match(line)
            if m:
                yield i, "field", (m.group(1).strip(), m.group(2).strip())
            else:
                yield i, "other", None


def _build(tag, line_no, fields, prompt_lines):
    cast_raw = re.split(r"[；;]", fields.get(FIELD_CAST, ""), maxsplit=1)[0].strip()
    cast_tbd = cast_raw == VALUE_TBD
    if cast_raw in ("", VALUE_NONE, VALUE_TBD):
        cast = None
    else:
        cast = [c.strip() for c in re.split(r"[,，、]", cast_raw) if c.strip()]
    base = fields.get(FIELD_BASE, "").strip()
    return Section(
        tag=tag,
        fields=dict(fields),
        prompt="\n".join(prompt_lines),
        cast=cast,
        cast_tbd=cast_tbd,
        base=None if base in ("", VALUE_NONE) else base,
        done=fields.get(FIELD_DONE, "").strip() == VALUE_TRUE,
        line_no=line_no,
    )


def parse_spec(text: str) -> list[Section]:
    sections = []
    current = None  # (tag, line_no, fields, prompt_lines)
    fence_count = 0  # 只取每段第一個 prompt 區塊
    for i, kind, payload in _scan(text.splitlines()):
        if kind == "heading":
            if current:
                sections.append(_build(*current))
            current = (payload, i + 1, {}, [])
            fence_count = 0
        elif current is None:
            continue
        elif kind == "field" and payload[0] not in current[2]:
            current[2][payload[0]] = payload[1]
        elif kind == "fence_open":
            fence_count += 1
        elif kind == "prompt" and fence_count == 1:
            current[3].append(payload)
    if current:
        sections.append(_build(*current))
    tags = set()
    for s in sections:
        if s.tag in tags:
            raise SpecError(f"duplicate tag: {s.tag}")
        tags.add(s.tag)
    return sections


def failure_field(provider: str = "gpt") -> str:
    return FAILURE_FIELDS.get(provider, FIELD_FAILURES)


def failure_count(s: Section, provider: str = "gpt") -> int:
    value = s.fields.get(failure_field(provider), "").strip()
    if not value:
        return 0
    if not re.fullmatch(r"[0-9]+", value):
        raise SpecError(f"invalid failure count: {s.tag}")
    return int(value)


def md_skip_reason(s: Section, failure_limit: int = 3, provider: str = "gpt") -> str | None:
    if s.done:
        return "processed"
    if STATUS_PENDING_REVIEW in s.fields.get(FIELD_STATUS, ""):
        return "pending_review"
    if not s.prompt.strip():
        return "empty_prompt"
    if s.cast_tbd:
        return "cast_tbd"
    if failure_limit > 0 and failure_count(s, provider) >= failure_limit:
        return "failure_limit"
    return None


# ---- 寫回 ----

def increment_failure(path: Path, tag: str, provider: str = "gpt") -> int:
    """指定模式的失敗次數加一次；保留 BOM、換行與其他內容，舊檔自動補欄位。"""
    field = failure_field(provider)
    path = Path(path)
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    sections = parse_spec(text)
    section = next((s for s in sections if s.tag == tag), None)
    if section is None:
        raise SpecError(f"tag not found: {tag}")
    count = failure_count(section, provider) + 1
    lines = text.splitlines(keepends=True)
    current = None
    target = anchor = last_fail = None
    for i, kind, payload in _scan(lines):
        if kind == "heading":
            current = payload
        elif kind == "field" and current == tag:
            if payload[0] == field:
                if target is not None:
                    raise SpecError(f"duplicate failure count: {tag}")
                target = i
            elif payload[0] in FAILURE_FIELDS.values():
                last_fail = i
            elif payload[0] == FIELD_DONE:
                anchor = i
    if target is not None:
        ending = lines[target][len(lines[target].rstrip("\r\n")):]
        lines[target] = f"- {field}：{count}{ending}"
    else:
        if anchor is None:
            raise SpecError(f"done field missing: {tag}")
        after = last_fail if last_fail is not None else anchor  # 接在既有失敗次數欄位後面，沒有就接在「已處理」後面
        ending = lines[after][len(lines[after].rstrip("\r\n")):]
        newline = ending or ("\r\n" if "\r\n" in text else "\n")
        if not ending:
            lines[after] += newline
        lines.insert(after + 1, f"- {field}：{count}{newline}")
    data = "".join(lines).encode("utf-8")
    atomic_write_bytes(path, (b"\xef\xbb\xbf" if bom else b"") + data)
    return count

def mark_done(path: Path, tag: str) -> None:
    """把指定段落的「- 已處理：」改成「- 已處理：true」，其餘位元組不動。"""
    path = Path(path)
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    lines = text.splitlines(keepends=True)
    current = None
    target = None
    for i, kind, payload in _scan(lines):
        if kind == "heading":
            current = payload
        elif kind == "field" and current == tag and payload[0] == FIELD_DONE:
            target = i
            break
    if target is None:
        raise SpecError(f"tag not found: {tag}")
    line = lines[target]
    ending = line[len(line.rstrip("\r\n")):]
    lines[target] = f"- {FIELD_DONE}：{VALUE_TRUE}{ending}"
    data = "".join(lines).encode("utf-8")
    atomic_write_bytes(path, (b"\xef\xbb\xbf" if bom else b"") + data)


@dataclass(frozen=True)
class ImageSyncPlan:
    original: bytes
    updated: bytes
    total: int
    to_true: int
    to_false: int


def plan_image_sync(path: Path, out_dir: Path) -> ImageSyncPlan:
    """比對需求與原圖／產圖器版本圖；只準備差異，不寫檔。"""
    raw = Path(path).read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    sections = parse_spec(text)
    if not Path(out_dir).is_dir():
        raise SpecError("輸出資料夾不存在")
    names = {p.name for p in Path(out_dir).iterdir() if p.is_file()}
    lines = text.splitlines(keepends=True)
    fields = {}
    current = None
    for i, kind, payload in _scan(lines):
        if kind == "heading":
            current = payload
        elif kind == "field" and current is not None and payload[0] == FIELD_DONE:
            if current in fields:
                raise SpecError(f"已處理欄位重複：{current}")
            fields[current] = i
    total = to_true = to_false = 0
    for section in sections:
        tag = section.tag
        if not tag or re.search(r'[\\/:*?"<>|]', tag) or tag.rstrip(' .') != tag or tag not in fields:
            continue
        total += 1
        pattern = re.compile(re.escape(tag) + r'_(?:0[2-9]|[1-9][0-9]+)\.png\Z')
        exists = f"{tag}.png" in names or any(pattern.fullmatch(name) for name in names)
        value = section.fields[FIELD_DONE]
        new_value = "true" if exists and value != "true" else "false" if not exists and value == "true" else None
        if new_value is None:
            continue
        to_true += new_value == "true"
        to_false += new_value == "false"
        i = fields[tag]
        ending = lines[i][len(lines[i].rstrip("\r\n")):]
        lines[i] = f"- {FIELD_DONE}：{new_value}{ending}"
    updated = (b"\xef\xbb\xbf" if bom else b"") + "".join(lines).encode("utf-8")
    return ImageSyncPlan(raw, updated, total, to_true, to_false)


def apply_image_sync(path: Path, plan: ImageSyncPlan) -> None:
    path = Path(path)
    if path.read_bytes() != plan.original:
        raise SpecError("需求檔已變更，請重新同步")
    if plan.updated != plan.original:
        atomic_write_bytes(path, plan.updated)
