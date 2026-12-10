"""佇列列（MD＋輸出資料夾）→ 可派工作清單。

📖 設計說明：docs/superpowers/specs/2026-10-19-gpt-image-auto-producer-design.md §4、§5
"""
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

import re

from mdspec import FIELD_DONE, SpecError, failure_count, md_skip_reason, parse_spec

READY = "ready"
SKIPPED = "skipped"
FAILED = "failed"
UNCHECKED = "unchecked"  # 狀態清單取消勾選

JOB_REASONS = ("base_missing", "base_unknown", "missing_ref", "row_error", "bad_tag", "done_field_missing", "unchecked", "invalid_failure_count")
_BAD_TAG = re.compile(r'[\\/:*?"<>|]')
ROW_ERRORS = ("md_missing", "md_unreadable", "duplicate_tag", "out_missing", "ref_missing")
REF_EXTS = (".png", ".jpg", ".jpeg", ".webp")
IMAGE_EXTS = frozenset((*REF_EXTS, ".gif", ".bmp", ".tif", ".tiff"))


def find_refs(ref_dir: Path, code: str) -> list[Path]:
    """精確比對主檔名，收集同名圖片；副檔名不分大小寫。"""
    try:
        return sorted(
            (p for p in Path(ref_dir).iterdir()
             if p.is_file() and p.stem == code and p.suffix.lower() in IMAGE_EXTS),
            key=lambda p: p.name,
        )
    except OSError:
        return []


@dataclass
class QueueRow:
    enabled: bool = True
    md_path: str = ""
    out_dir: str = ""
    ref_dir: str = ""  # 空 = 用共用參考圖資料夾


@dataclass
class Job:
    row_index: int
    md_path: Path
    out_dir: Path
    tag: str
    prompt: str
    images: list = field(default_factory=list)
    status: str = READY
    reason: str | None = None

    @property
    def key(self) -> str:
        return job_key(self.md_path, self.tag)


def job_key(md_path, tag: str) -> str:
    return os.path.normcase(str(Path(md_path).resolve())) + "|" + tag


def output_path(job: Job) -> Path:
    return job.out_dir / f"{job.tag}.png"


def find_ref(ref_dir: Path, code: str) -> Path | None:
    """大小寫敏感比對主檔名，副檔名不分大小寫；依 REF_EXTS 優先序回傳第一張圖片。"""
    matches = find_refs(ref_dir, code)
    if not matches:
        return None
    order = {ext: i for i, ext in enumerate(REF_EXTS)}
    return min(matches, key=lambda p: (order.get(p.suffix.lower(), len(REF_EXTS)), p.name))


def _row_jobs(index: int, row: QueueRow, shared_ref_dir: str, failure_limit: int, provider: str = "gpt"):
    md = Path(row.md_path)
    if not md.is_file():
        return [], "md_missing"
    try:
        sections = parse_spec(md.read_text(encoding="utf-8-sig"))
    except SpecError:
        return [], "duplicate_tag"
    except (OSError, UnicodeDecodeError):
        return [], "md_unreadable"
    out = Path(row.out_dir) if row.out_dir else None
    if out is None or not out.is_dir():
        return [], "out_missing"
    ref_raw = row.ref_dir or shared_ref_dir
    ref = Path(ref_raw) if ref_raw else None
    def skip_reason(s):
        try:
            failure_count(s, provider)
            return md_skip_reason(s, failure_limit, provider)
        except SpecError:
            return "invalid_failure_count"

    needs_ref = any(s.cast and skip_reason(s) is None for s in sections)
    if needs_ref and (ref is None or not ref.is_dir()):
        return [], "ref_missing"

    tags = {s.tag for s in sections}
    jobs = []
    for s in sections:
        job = Job(row_index=index, md_path=md, out_dir=out, tag=s.tag, prompt=s.prompt)
        jobs.append(job)
        reason = skip_reason(s)
        if reason:
            job.status, job.reason = (FAILED if reason == "invalid_failure_count" else SKIPPED), reason
            continue
        # 送出前就攔下：生完圖才發現存不了檔或寫不回 MD，會每輪重產燒額度
        if _BAD_TAG.search(s.tag) or s.tag.rstrip(" .") != s.tag:
            job.status, job.reason = FAILED, "bad_tag"
            continue
        if FIELD_DONE not in s.fields:
            job.status, job.reason = FAILED, "done_field_missing"
            continue
        if s.base:
            if s.base not in tags:
                job.status, job.reason = FAILED, "base_unknown"
                continue
            base_file = find_ref(out, s.base)
            if base_file is None:
                job.status, job.reason = SKIPPED, "base_missing"
                continue
            job.images.append(base_file)
        for code in s.cast or []:
            paths = find_refs(ref, code)
            if not paths:
                job.status, job.reason = FAILED, f"missing_ref:{code}"
                job.images = []
                break
            job.images.extend(p for p in paths if p not in job.images)
    return jobs, None


def is_selectable(job) -> bool:
    """狀態清單能勾選的段落：待跑的，或被取消勾選的。"""
    return job.status == READY or job.reason == UNCHECKED


def apply_selection(jobs: list[Job], excluded) -> list[Job]:
    """套用狀態清單的勾選：取消勾選的待跑段落改成跳過，重新勾選就恢復待跑。不寫 MD、不存設定檔。"""
    result = []
    for j in jobs:
        if j.status == READY and j.key in excluded:
            j = replace(j, status=SKIPPED, reason=UNCHECKED)
        elif j.reason == UNCHECKED and j.key not in excluded:
            j = replace(j, status=READY, reason=None)
        result.append(j)
    return result


def build_jobs(rows: list[QueueRow], shared_ref_dir: str, failure_limit: int = 3,
               provider: str = "gpt") -> tuple[list[Job], list[str]]:
    jobs, errors = [], []
    for i, row in enumerate(rows):
        if not row.enabled or not row.md_path.strip():
            continue
        row_jobs, error = _row_jobs(i, row, shared_ref_dir, failure_limit, provider)
        if error:
            errors.append(f"row {i + 1}: row_error:{error}")
        jobs.extend(row_jobs)
    return jobs, errors
