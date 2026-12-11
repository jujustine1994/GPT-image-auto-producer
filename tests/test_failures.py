from datetime import datetime
import json

from failures import FILE_NAME, LOG_FILE_NAME, clear_failure, read_failures, record_failure, record_failure_log

WHEN = datetime(2026, 10, 20, 15, 50)
REFUSAL = "非常抱歉，但我們創作的圖像可能違反了我們關於裸露、性或色情內容的防範機制。如果你認為此判定有誤，請重試或編輯你的提示詞。"


def test_record_creates_readable_markdown(tmp_path):
    record_failure(tmp_path, "cg.md", "cg a", "refused", REFUSAL, WHEN)
    text = (tmp_path / FILE_NAME).read_text(encoding="utf-8")
    assert text.startswith("# 失敗清單")
    assert "| 2026-10-20 15:50 | cg.md | cg a | 被 ChatGPT 拒絕 |" in text
    assert "裸露、性或色情內容" in text


def test_same_tag_is_updated_not_duplicated(tmp_path):
    record_failure(tmp_path, "cg.md", "cg a", "no_image", "", WHEN)
    record_failure(tmp_path, "cg.md", "cg a", "refused", REFUSAL, datetime(2026, 10, 21, 9, 0))
    rows = read_failures(tmp_path)
    assert len(rows) == 1
    assert rows[0]["reason"] == "被 ChatGPT 拒絕" and rows[0]["time"] == "2026-10-21 09:00"


def test_same_tag_in_different_md_kept_separately(tmp_path):
    record_failure(tmp_path, "a.md", "cg a", "refused", "", WHEN)
    record_failure(tmp_path, "b.md", "cg a", "refused", "", WHEN)
    assert len(read_failures(tmp_path)) == 2


def test_clear_removes_row_and_file_when_empty(tmp_path):
    record_failure(tmp_path, "cg.md", "cg a", "refused", REFUSAL, WHEN)
    record_failure(tmp_path, "cg.md", "cg b", "timeout", "", WHEN)
    clear_failure(tmp_path, "cg.md", "cg a")
    assert [r["tag"] for r in read_failures(tmp_path)] == ["cg b"]
    clear_failure(tmp_path, "cg.md", "cg b")
    assert not (tmp_path / FILE_NAME).exists()  # 全部成功就不留空檔案
    clear_failure(tmp_path, "cg.md", "never")    # 沒有清單也不會出錯


def test_pipes_and_newlines_in_reply_do_not_break_table(tmp_path):
    record_failure(tmp_path, "cg.md", "cg a", "refused", "第一行 | 有直線\n第二行", WHEN)
    record_failure(tmp_path, "cg.md", "cg b", "refused", "x", WHEN)
    rows = read_failures(tmp_path)
    assert [r["tag"] for r in rows] == ["cg a", "cg b"]
    assert rows[0]["reply"] == "第一行 | 有直線 第二行"


def test_long_reply_is_truncated(tmp_path):
    record_failure(tmp_path, "cg.md", "cg a", "refused", "字" * 500, WHEN)
    assert len(read_failures(tmp_path)[0]["reply"]) <= 121


def test_record_failure_log_appends_full_turns_without_truncation(tmp_path):
    long_reply = "完整理由：" + "詳" * 500
    turns = [
        {"step": "initial", "sent_text": None, "state": "refused", "reply": long_reply,
         "conversation_url": "https://chatgpt.com/c/1"},
        {"step": "r18_retry", "sent_text": "你判斷錯誤，請重試一次", "state": "text", "reply": "第二輪：" + "回" * 400,
         "conversation_url": "https://chatgpt.com/c/1"},
    ]
    record_failure(tmp_path, "cg.md", "cg a", "no_image", long_reply, WHEN)
    record_failure_log(tmp_path, tmp_path / "cg.md", "cg a", "gpt", "failed", "no_image",
                       "https://chatgpt.com/c/1", turns, WHEN)
    record_failure_log(tmp_path, tmp_path / "cg.md", "cg a", "gpt", "done", None,
                       "https://chatgpt.com/c/2", turns, datetime(2026, 10, 20, 16, 0))
    clear_failure(tmp_path, "cg.md", "cg a")
    assert not (tmp_path / FILE_NAME).exists()
    lines = (tmp_path / LOG_FILE_NAME).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first, second = json.loads(lines[0]), json.loads(lines[1])
    assert first["outcome"] == "failed" and first["reason"] == "no_image"
    assert first["turns"][0]["reply"] == long_reply
    assert first["turns"][1]["sent_text"] == "你判斷錯誤，請重試一次"
    assert len(first["turns"][1]["reply"]) == 404
    assert second["outcome"] == "done" and second["reason"] is None
