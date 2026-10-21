import io
import json
from datetime import datetime

import pytest
from PIL import Image

from imaging import save_png
from jobs import QueueRow
from limits import parse_reset_time
from profiles import (Profile, delete_profile, get_last, list_profiles, load_profile,
                      save_profile, set_last)
from store import Store


# ---- profiles ----

def test_profile_roundtrip_and_last(tmp_path):
    p = Profile(shared_ref_dir="C:/ref", tabs=3)
    p.rows[0] = QueueRow(enabled=False, md_path="a.md", out_dir="out", ref_dir="r")
    save_profile(tmp_path, "遊戲A", p)
    set_last(tmp_path, "遊戲A")
    assert list_profiles(tmp_path) == ["遊戲A"]
    assert get_last(tmp_path) == "遊戲A"
    q = load_profile(tmp_path, "遊戲A")
    assert q.tabs == 3 and q.shared_ref_dir == "C:/ref"
    assert q.rows[0] == QueueRow(enabled=False, md_path="a.md", out_dir="out", ref_dir="r")
    delete_profile(tmp_path, "遊戲A")
    assert list_profiles(tmp_path) == []


def test_rows_padded_to_ten(tmp_path):
    (tmp_path / "x.json").write_text(json.dumps({"rows": [{"md_path": "a.md"}]}), encoding="utf-8")
    p = load_profile(tmp_path, "x")
    assert len(p.rows) == 10 and p.rows[0].md_path == "a.md" and p.rows[9] == QueueRow()


def test_values_clamped(tmp_path):
    # 只擋不合理的值（分頁 0、負數、最長小於最短），不設上限：要開多少分頁、間隔多短由使用者決定
    (tmp_path / "x.json").write_text(json.dumps(
        {"tabs": 0, "delay_min": 40, "delay_max": 10, "limit_wait_min": 0,
         "job_timeout_min": 0, "unknown": 5}), encoding="utf-8")
    p = load_profile(tmp_path, "x")
    assert (p.tabs, p.delay_min, p.delay_max, p.limit_wait_min, p.job_timeout_min) == (1, 40, 40, 1, 1)


def test_no_upper_limits(tmp_path):
    (tmp_path / "x.json").write_text(json.dumps(
        {"tabs": 20, "delay_min": 0, "delay_max": 0, "limit_wait_min": 5000, "job_timeout_min": 500}),
        encoding="utf-8")
    p = load_profile(tmp_path, "x")
    assert (p.tabs, p.delay_min, p.delay_max, p.limit_wait_min, p.job_timeout_min) == (20, 0, 0, 5000, 500)


def test_negative_delay_becomes_zero(tmp_path):
    (tmp_path / "x.json").write_text(json.dumps({"delay_min": -5, "delay_max": -1}), encoding="utf-8")
    p = load_profile(tmp_path, "x")
    assert (p.delay_min, p.delay_max) == (0, 0)


def test_defaults():
    p = Profile()
    assert (p.tabs, p.delay_min, p.delay_max, p.limit_wait_min, p.job_timeout_min) == (2, 30, 90, 60, 10)
    assert p.followup_text == "請直接生成圖片，不要提問。"


def test_corrupt_profile_returns_default_and_keeps_file(tmp_path):
    f = tmp_path / "x.json"
    f.write_text("{broken", encoding="utf-8")
    assert load_profile(tmp_path, "x") == Profile()
    assert f.read_text(encoding="utf-8") == "{broken"


def test_invalid_name_rejected(tmp_path):
    with pytest.raises(ValueError):
        save_profile(tmp_path, "a/b", Profile())


# ---- limits ----

NOW = datetime(2026, 10, 19, 14, 0)  # Monday


@pytest.mark.parametrize("text,expected", [
    ("You've hit the limit. Try again in 2 hours.", datetime(2026, 10, 19, 16, 0)),
    ("try again in 1 hour and 5 minutes", datetime(2026, 10, 19, 15, 5)),
    ("try again in 45 minutes", datetime(2026, 10, 19, 14, 45)),
    ("You can create more images after 3:45 PM", datetime(2026, 10, 19, 15, 45)),
    ("until 13:30", datetime(2026, 10, 20, 13, 30)),
    ("請在 45 分鐘後再試", datetime(2026, 10, 19, 14, 45)),
    ("約 2 小時後重置", datetime(2026, 10, 19, 16, 0)),
    ("下午3:45 之後可以再產生", datetime(2026, 10, 19, 15, 45)),
    ("上午 9:10 重置", datetime(2026, 10, 20, 9, 10)),
    ("15:45 之後", datetime(2026, 10, 19, 15, 45)),
    ("或等待用量在 於 星期日 重置", datetime(2026, 10, 25, 0, 0)),
    ("resets on Wednesday", datetime(2026, 10, 21, 0, 0)),
    ("limit reached", None),
    # 2026-10-20 實際看到的產圖速率限制（ChatGPT 用文字回覆，不是橫幅）
    ("目前因圖片生成速率限制，無法產生新的側面圖，需要等待約 3 分鐘。", datetime(2026, 10, 19, 14, 3)),
])
def test_parse_reset_time(text, expected):
    assert parse_reset_time(text, NOW) == expected


# ---- imaging ----

def _img_bytes(fmt):
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, fmt)
    return buf.getvalue()


def test_png_written_as_is(tmp_path):
    data = _img_bytes("PNG")
    save_png(data, tmp_path / "a.png")
    assert (tmp_path / "a.png").read_bytes() == data


def test_webp_converted_to_png(tmp_path):
    save_png(_img_bytes("WEBP"), tmp_path / "a.png")
    assert Image.open(tmp_path / "a.png").format == "PNG"


def test_overwrites_existing(tmp_path):
    (tmp_path / "a.png").write_bytes(b"old")
    data = _img_bytes("PNG")
    save_png(data, tmp_path / "a.png")
    assert (tmp_path / "a.png").read_bytes() == data


def test_garbage_raises(tmp_path):
    with pytest.raises(ValueError):
        save_png(b"xx", tmp_path / "a.png")
    assert not (tmp_path / "a.png").exists()


# ---- store ----

def test_running_then_stale_after_reopen(tmp_path):
    db = tmp_path / "state.db"
    s = Store(db)
    s.mark_running("k1", "a.md", "cg a")
    s.set_conversation("k1", "https://chatgpt.com/c/1")
    s.mark_running("k2", "a.md", "cg b")
    s.clear("k2")
    s.close()
    s2 = Store(db)
    assert s2.stale() == ["k1"]
    s2.clear_all_running()
    assert s2.stale() == []
    s2.close()
