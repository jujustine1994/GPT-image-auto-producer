"""生圖需求 MD 解析與「已處理」寫回。

📖 設計說明：docs/superpowers/specs/2026-10-19-gpt-image-auto-producer-design.md §4
"""
import re
from dataclasses import dataclass
from pathlib import Path

from fsutil import atomic_write_bytes

# ---- 資料常數（會拿去跟檔案內容比對，不可翻譯） ----
FIELD_CAST = "出場人物"
FIELD_BASE = "底圖"
FIELD_DONE = "已處理"
FIELD_STATUS = "狀態"
VALUE_NONE = "無"
VALUE_TBD = "待填"
VALUE_TRUE = "true"
STATUS_PENDING_REVIEW = "待審"

MD_REASONS = ("processed", "pending_review", "empty_prompt", "cast_tbd")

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


def md_skip_reason(s: Section) -> str | None:
    if s.done:
        return "processed"
    if STATUS_PENDING_REVIEW in s.fields.get(FIELD_STATUS, ""):
        return "pending_review"
    if not s.prompt.strip():
        return "empty_prompt"
    if s.cast_tbd:
        return "cast_tbd"
    return None


# ---- 寫回 ----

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
