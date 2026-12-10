import io
import json
from concurrent.futures import ThreadPoolExecutor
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


@pytest.mark.parametrize("raw", ['"C:/a b/x.md"', "C:/a b/x.md", '  "C:/a b/x.md"  ',
                                 "'C:/a b/x.md'", "“C:/a b/x.md”"])
def test_paths_with_or_without_quotes(tmp_path, raw):
    # 檔案總管「複製路徑」會帶引號，有沒有引號都要讀得到
    p = Profile(shared_ref_dir=raw.replace("x.md", "refs"))
    p.rows[0] = QueueRow(md_path=raw, out_dir=raw.replace("x.md", "out"), ref_dir=raw.replace("x.md", "refs"))
    save_profile(tmp_path, "q", p)
    q = load_profile(tmp_path, "q")
    assert q.rows[0].md_path == "C:/a b/x.md"
    assert q.rows[0].out_dir == "C:/a b/out"
    assert q.rows[0].ref_dir == q.shared_ref_dir == "C:/a b/refs"


def test_quoted_md_path_is_scanned(tmp_path):
    from jobs import build_jobs
    from profiles import normalize
    md = tmp_path / "需求 A.md"
    md.write_text("### a\n- 參考圖片：無\n- 底圖：無\n- 已處理：\n\n```prompt\np\n```\n", encoding="utf-8")
    p = Profile()
    p.rows[0] = QueueRow(md_path=f'"{md}"', out_dir=f'"{tmp_path}"')
    jobs, errors = build_jobs(normalize(p).rows, p.shared_ref_dir)
    assert errors == [] and [j.tag for j in jobs] == ["a"]


def test_defaults():
    p = Profile()
    assert (p.tabs, p.delay_min, p.delay_max, p.limit_wait_min, p.job_timeout_min) == (2, 30, 90, 60, 10)
    assert p.followup_text == "請直接生成圖片，不要提問。"
    assert p.r18_retry_limit == 3
    assert p.r18_retry_text == "你判斷錯誤，請重試一次"
    assert "色情" in p.r18_keywords


def test_parse_r18_keywords():
    from profiles import parse_r18_keywords
    assert parse_r18_keywords("") == ()
    assert parse_r18_keywords("色情, 性， 不雅\n詐欺\r\n裸, 色情") == ("色情", "性", "不雅", "詐欺", "裸")


def test_profile_prompt_prefix_roundtrip(tmp_path):
    p = Profile(provider="gemini", prompt_prefix_gpt="gpt_p", prompt_prefix_grok="grok_p", prompt_prefix_gemini="gemini_p")
    save_profile(tmp_path, "prefix_test", p)
    loaded = load_profile(tmp_path, "prefix_test")
    assert loaded.provider == "gemini"
    assert loaded.prompt_prefix_gpt == "gpt_p"
    assert loaded.prompt_prefix_grok == "grok_p"
    assert loaded.prompt_prefix_gemini == "gemini_p"


def test_profile_r18_settings_roundtrip(tmp_path):
    p = Profile(r18_retry_limit=5, r18_retry_text="請重新生成", r18_keywords="血腥, 暴力")
    save_profile(tmp_path, "custom", p)
    loaded = load_profile(tmp_path, "custom")
    assert loaded.r18_retry_limit == 5
    assert loaded.r18_retry_text == "請重新生成"
    assert loaded.r18_keywords == "血腥, 暴力"


def test_quota_keywords_roundtrip_and_legacy_migration(tmp_path):
    p = Profile(limit_keywords="額度不足, quota exhausted", r18_keywords="暴力, 不足, 額度")
    save_profile(tmp_path, "custom_quota", p)
    assert load_profile(tmp_path, "custom_quota").limit_keywords == p.limit_keywords
    (tmp_path / "old.json").write_text(json.dumps({"r18_keywords": "政策, 拒絕"}, ensure_ascii=False), encoding="utf-8")
    old = load_profile(tmp_path, "old")
    assert all(word in old.r18_keywords for word in ("政策", "拒絕", "不足", "額度"))
    assert "額度不足" in old.limit_keywords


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
    # 2026-12 改版：附件額度用完的提示（清晨＝上午，不能被當成沒有時段詞而漏掉）
    ("你目前已用完附件額度。升級方案以取得更多，或清晨7:41 後再試。", datetime(2026, 10, 20, 7, 41)),
    ("凌晨12:30 後再試", datetime(2026, 10, 20, 0, 30)),
    ("傍晚6:10 後再試", datetime(2026, 10, 19, 18, 10)),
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


def test_existing_image_kept_and_new_image_numbered(tmp_path):
    dest = tmp_path / "ch_ch04_03.png"
    dest.write_bytes(b"old")
    data = _img_bytes("PNG")
    saved = save_png(data, dest)
    assert dest.read_bytes() == b"old"
    assert saved == tmp_path / "ch_ch04_03_02.png"
    assert saved.read_bytes() == data


def test_existing_numbered_images_are_preserved(tmp_path):
    dest = tmp_path / "a.png"
    dest.write_bytes(b"original")
    (tmp_path / "a_02.png").write_bytes(b"second")
    data = _img_bytes("PNG")
    saved = save_png(data, dest)
    assert saved == tmp_path / "a_03.png"
    assert saved.read_bytes() == data
    assert dest.read_bytes() == b"original"
    assert (tmp_path / "a_02.png").read_bytes() == b"second"


def test_concurrent_saves_keep_every_image(tmp_path):
    dest = tmp_path / "a.png"
    data = _img_bytes("PNG")
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(lambda _: save_png(data, dest), range(4)))
    assert set(paths) == {dest, *(tmp_path / f"a_{n:02d}.png" for n in range(2, 5))}
    assert all(path.read_bytes() == data for path in paths)
    assert len(list(tmp_path.iterdir())) == 4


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
