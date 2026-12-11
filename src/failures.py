"""每個輸出資料夾的 `_失敗清單.md`：記下哪幾張沒產出、原因、ChatGPT 回了什麼。

MD 只寫累計失敗次數、不寫失敗原因，所以另存這份給人看、拿去改 prompt。
同一份 MD 的同一個 tag 只留最新一列；之後成功產出就自動移除，全部成功就刪掉檔案。
審查事件另追加至 `_審查紀錄.jsonl`；沒出圖或曾經追問的完整回覆追加至 `_失敗紀錄.jsonl`，成功後皆保留。
"""
import re
import json
from datetime import datetime
from pathlib import Path

from fsutil import atomic_write_bytes
from texts import reason_text

FILE_NAME = "_失敗清單.md"
LOG_FILE_NAME = "_失敗紀錄.jsonl"
REPLY_LIMIT = 120
HEADER = ("# 失敗清單\n\n"
          "> GPT 圖片產生器自動產生。成功產出後該列會自動移除；全部成功時這個檔案會被刪掉。\n\n"
          "| 時間 | MD | tag | 原因 | ChatGPT 回覆（節錄） |\n"
          "|---|---|---|---|---|\n")
_COLUMNS = ("time", "md", "tag", "reason", "reply")
_SPLIT = re.compile(r"(?<!\\)\|")


def record_moderation(out_dir, md_path, tag, provider, attempt, reply, conversation_url, when):
    """永久保留審查事件；成功後不隨失敗清單移除。回覆為站台自述、非驗證過的診斷。"""
    record = {"time": when.isoformat(timespec="seconds"), "md_path": str(md_path),
              "tag": tag, "provider": provider, "attempt": attempt,
              "reply": reply, "conversation_url": conversation_url}
    with (Path(out_dir) / "_審查紀錄.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def record_failure_log(out_dir, md_path, tag, provider, outcome, reason, conversation_url, turns, when):
    """永久保留沒出圖與追問過程的完整站台回覆，成功後不隨失敗清單移除。"""
    record = {
        "time": when.isoformat(timespec="seconds"),
        "md_path": str(md_path),
        "tag": tag,
        "provider": provider,
        "outcome": outcome,
        "reason": reason,
        "conversation_url": conversation_url,
        "turns": list(turns),
    }
    with (Path(out_dir) / LOG_FILE_NAME).open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _uncell(text: str) -> str:
    return text.strip().replace("\\|", "|")


def read_failures(out_dir) -> list[dict]:
    path = Path(out_dir) / FILE_NAME
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        if not line.startswith("| ") or line.startswith("| 時間 "):
            continue
        cells = _SPLIT.split(line)[1:-1]
        if len(cells) == len(_COLUMNS):
            rows.append(dict(zip(_COLUMNS, (_uncell(c) for c in cells))))
    return rows


def _write(out_dir, rows: list[dict]) -> None:
    path = Path(out_dir) / FILE_NAME
    if not rows:
        path.unlink(missing_ok=True)
        return
    body = "".join("| " + " | ".join(_cell(r[c]) for c in _COLUMNS) + " |\n" for r in rows)
    atomic_write_bytes(path, (HEADER + body).encode("utf-8"))


def record_failure(out_dir, md_name: str, tag: str, reason: str, reply: str, when: datetime) -> None:
    reply = " ".join(str(reply or "").split())
    if len(reply) > REPLY_LIMIT:
        reply = reply[:REPLY_LIMIT] + "…"
    rows = [r for r in read_failures(out_dir) if (r["md"], r["tag"]) != (md_name, tag)]
    rows.append({"time": f"{when:%Y-%m-%d %H:%M}", "md": md_name, "tag": tag,
                 "reason": reason_text(reason), "reply": reply})
    _write(out_dir, rows)


def clear_failure(out_dir, md_name: str, tag: str) -> None:
    rows = read_failures(out_dir)
    kept = [r for r in rows if (r["md"], r["tag"]) != (md_name, tag)]
    if len(kept) != len(rows):
        _write(out_dir, kept)
