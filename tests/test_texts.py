from jobs import JOB_REASONS, ROW_ERRORS
from mdspec import MD_REASONS
from runner import RUN_REASONS
from texts import NEEDS_USER_TEXT, STATUS_TEXT, needs_user_text, reason_text, row_error_text


def test_every_reason_code_has_text():
    for code in MD_REASONS + RUN_REASONS + ("base_missing", "base_unknown"):
        assert reason_text(code) != code, code


def test_missing_ref_formatted():
    assert reason_text("missing_ref:lido base") == "缺參考圖：lido base"


def test_row_errors_have_text():
    for code in ROW_ERRORS:
        assert row_error_text(f"row 3: row_error:{code}").startswith("第 3 列："), code
        assert code not in row_error_text(f"row 3: row_error:{code}")


def test_statuses_have_text():
    for s in ("ready", "skipped", "failed", "running", "done"):
        assert s in STATUS_TEXT


def test_needs_user_known_and_unknown():
    for code in ("login", "challenge", "composer_missing", "tool_missing", "mode_switch_missing",
                 "upload_input_missing", "composer_mismatch", "send_disabled", "tab_lost",
                 "writeback_failed", "extension_unreachable", "open_tab_failed"):
        assert code in NEEDS_USER_TEXT
    assert "weird" in needs_user_text("weird")


def test_unknown_reason_returns_code():
    assert reason_text("zzz") == "zzz"
    assert JOB_REASONS
