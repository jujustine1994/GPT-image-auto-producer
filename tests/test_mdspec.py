import pytest

from mdspec import SpecError, mark_done, md_skip_reason, parse_spec


def test_failure_increment_preserves_bytes_and_prompt(tmp_path):
    from mdspec import increment_failure
    path = tmp_path / "cg.md"
    raw = b"\xef\xbb\xbf" + "### a\r\n- 已處理：\r\n\r\n```prompt\r\n- 失敗次數：99\r\n```\r\n### b\r\n- 已處理：\r\n".encode()
    path.write_bytes(raw)
    assert increment_failure(path, "a") == 1
    expected = raw.replace("- 已處理：\r\n".encode(), "- 已處理：\r\n- 失敗次數：1\r\n".encode(), 1)
    assert path.read_bytes() == expected
    assert increment_failure(path, "a") == 2
    assert path.read_bytes() == expected.replace("- 失敗次數：1".encode(), "- 失敗次數：2".encode())


def test_failure_counts_are_tracked_per_provider(tmp_path):
    from mdspec import failure_count, increment_failure
    path = tmp_path / "cg.md"
    path.write_bytes("### a\n- 已處理：\n- 失敗次數：2\n- 狀態：定稿\n".encode())
    assert increment_failure(path, "a", "grok") == 1
    assert increment_failure(path, "a", "grok") == 2
    assert increment_failure(path, "a", "gemini") == 1
    assert increment_failure(path, "a") == 3  # GPT 沿用舊欄位
    text = path.read_text(encoding="utf-8")
    assert text == "### a\n- 已處理：\n- 失敗次數：3\n- Grok失敗次數：2\n- Gemini失敗次數：1\n- 狀態：定稿\n"
    s = parse_spec(text)[0]
    assert (failure_count(s), failure_count(s, "grok"), failure_count(s, "gemini")) == (3, 2, 1)


def test_failure_limit_only_looks_at_current_provider():
    s = parse_spec("### a\n- 已處理：\n- 失敗次數：5\n- Grok失敗次數：1\n\n```prompt\nx\n```\n")[0]
    assert md_skip_reason(s, 3) == "failure_limit"
    assert md_skip_reason(s, 3, "gpt") == "failure_limit"
    assert md_skip_reason(s, 3, "grok") is None
    assert md_skip_reason(s, 3, "gemini") is None


@pytest.mark.parametrize("value", ["-1", "abc", "1.5"])
def test_invalid_failure_count_is_not_overwritten(tmp_path, value):
    from mdspec import increment_failure
    path = tmp_path / "cg.md"
    raw = f"### a\n- 已處理：\n- 失敗次數：{value}\n".encode()
    path.write_bytes(raw)
    with pytest.raises(SpecError):
        increment_failure(path, "a")
    assert path.read_bytes() == raw

SAMPLE = """# 生圖需求

- 參考圖片：header should be ignored

### cg ch04_03（一般）
- 預期畫面：一句話描述
  - 子項：不算
- 劇情位置：Ch4
- 參考圖片：lido base、tirana dressed、enemy dragon；備註
- 底圖：無
- 已處理：
- 狀態：定稿

```prompt
第一行
  第二行 保留縮排
```

### cg ch04_04 ★ 精緻
- 預期畫面：x
- 劇情位置：x
- 參考圖片：無
- 底圖：cg ch04_03
- 已處理：true

```prompt
差分
```

### cg ch04_05
- 預期畫面：x
- 劇情位置：x
- 參考圖片：待填
- 底圖：無
- 已處理：
- 狀態：待審草案

```prompt
```
"""


def test_parse_tags_strip_grade_marks():
    assert [s.tag for s in parse_spec(SAMPLE)] == ["cg ch04_03", "cg ch04_04", "cg ch04_05"]


def test_header_before_first_section_ignored():
    assert parse_spec(SAMPLE)[0].cast[0] == "lido base"


def test_cast_codes_and_note():
    assert parse_spec(SAMPLE)[0].cast == ["lido base", "tirana dressed", "enemy dragon"]


def test_cast_separators_comma_and_ideographic():
    text = "### a\n- 參考圖片：charA, charB，charC、charD; note\n- 底圖：無\n- 已處理：\n\n```prompt\nx\n```\n"
    assert parse_spec(text)[0].cast == ["charA", "charB", "charC", "charD"]


def test_indented_subitems_not_fields():
    assert "子項" not in parse_spec(SAMPLE)[0].fields


def test_prompt_verbatim():
    assert parse_spec(SAMPLE)[0].prompt == "第一行\n  第二行 保留縮排"


def test_cast_none_and_tbd():
    s = parse_spec(SAMPLE)
    assert s[1].cast is None and not s[1].cast_tbd
    assert s[2].cast_tbd


def test_base_tag():
    s = parse_spec(SAMPLE)
    assert s[1].base == "cg ch04_03"
    assert s[0].base is None


def test_skip_reasons():
    assert [md_skip_reason(s) for s in parse_spec(SAMPLE)] == [None, "processed", "pending_review"]


def test_empty_prompt_reason():
    text = "### a\n- 參考圖片：無\n- 底圖：無\n- 已處理：\n\n```prompt\n\n```\n"
    assert md_skip_reason(parse_spec(text)[0]) == "empty_prompt"


def test_cast_tbd_reason():
    text = "### a\n- 參考圖片：待填\n- 底圖：無\n- 已處理：\n\n```prompt\nx\n```\n"
    assert md_skip_reason(parse_spec(text)[0]) == "cast_tbd"


def test_duplicate_tag_raises():
    with pytest.raises(SpecError):
        parse_spec(SAMPLE + "\n### cg ch04_03\n- 已處理：\n")


def test_field_order_free():
    text = "### a\n- 已處理：true\n- 參考圖片：x y\n- 底圖：無\n"
    s = parse_spec(text)[0]
    assert s.done and s.cast == ["x y"]


def test_prompt_fence_hides_headings_and_fields():
    text = ("### a\n- 參考圖片：無\n- 底圖：無\n- 已處理：\n\n```prompt\n"
            "### not a section\n- 狀態：待審\n- 已處理：true\n```\n")
    sections = parse_spec(text)
    assert len(sections) == 1
    s = sections[0]
    assert md_skip_reason(s) is None
    assert s.prompt == "### not a section\n- 狀態：待審\n- 已處理：true"


def _write(tmp_path, data: bytes):
    p = tmp_path / "cg.md"
    p.write_bytes(data)
    return p


def test_writeback_only_changes_done_line(tmp_path):
    p = _write(tmp_path, SAMPLE.encode("utf-8"))
    mark_done(p, "cg ch04_03")
    before = SAMPLE.splitlines()
    after = p.read_text(encoding="utf-8").splitlines()
    diff = [(a, b) for a, b in zip(before, after) if a != b]
    assert diff == [("- 已處理：", "- 已處理：true")]
    assert len(before) == len(after)


def test_writeback_preserves_crlf_and_bom(tmp_path):
    original = b"\xef\xbb\xbf" + SAMPLE.replace("\n", "\r\n").encode("utf-8")
    p = _write(tmp_path, original)
    mark_done(p, "cg ch04_05")
    expected = original.replace(
        "- 已處理：\r\n- 狀態：待審草案".encode("utf-8"),
        "- 已處理：true\r\n- 狀態：待審草案".encode("utf-8"))
    assert p.read_bytes() == expected


def test_writeback_mixed_line_endings(tmp_path):
    text = "### a\r\n- 參考圖片：無\n- 已處理：\r\n- 底圖：無\n"
    p = _write(tmp_path, text.encode("utf-8"))
    mark_done(p, "a")
    assert p.read_bytes() == text.replace("- 已處理：\r\n", "- 已處理：true\r\n").encode("utf-8")


def test_writeback_relocates_by_tag(tmp_path):
    p = _write(tmp_path, SAMPLE.encode("utf-8"))
    parse_spec(p.read_text(encoding="utf-8"))
    p.write_text("前言\n" * 5 + SAMPLE, encoding="utf-8")
    mark_done(p, "cg ch04_05")
    s = {x.tag: x for x in parse_spec(p.read_text(encoding="utf-8"))}
    assert s["cg ch04_05"].done and not s["cg ch04_03"].done


def test_writeback_skips_fake_field_in_prompt(tmp_path):
    text = "### a\n```prompt\n- 已處理：\n```\n- 已處理：\n"
    p = _write(tmp_path, text.encode("utf-8"))
    mark_done(p, "a")
    assert p.read_text(encoding="utf-8") == "### a\n```prompt\n- 已處理：\n```\n- 已處理：true\n"


def test_writeback_missing_tag_raises(tmp_path):
    p = _write(tmp_path, SAMPLE.encode("utf-8"))
    with pytest.raises(SpecError):
        mark_done(p, "nope")


def test_writeback_existing_value_overwritten(tmp_path):
    p = _write(tmp_path, "### a\n- 已處理：  \n".encode("utf-8"))
    mark_done(p, "a")
    assert p.read_text(encoding="utf-8") == "### a\n- 已處理：true\n"


def test_sync_image_status_changes_only_done_fields(tmp_path):
    from mdspec import plan_image_sync, apply_image_sync
    raw = b"\xef\xbb\xbf" + ("### a\r\n- 已處理：\r\n```prompt\r\n- 已處理：fake\r\n```\r\n"
        "### b\r\n- 已處理：true\r\n### c\r\n- 已處理：\r\n"
        "### d\r\n- 已處理：false\r\n").encode()
    p = _write(tmp_path, raw)
    (tmp_path / 'a_02.png').write_bytes(b'img')
    (tmp_path / 'd_01.png').write_bytes(b'not a generated version')
    plan = plan_image_sync(p, tmp_path)
    assert (plan.total, plan.to_true, plan.to_false) == (4, 1, 1)
    apply_image_sync(p, plan)
    expected = raw.replace('- 已處理：\r\n'.encode(), '- 已處理：true\r\n'.encode(), 1)
    expected = expected.replace('### b\r\n- 已處理：true'.encode(), '### b\r\n- 已處理：false'.encode())
    assert p.read_bytes() == expected


def test_sync_refuses_changed_md_before_write(tmp_path):
    from mdspec import plan_image_sync, apply_image_sync
    p = _write(tmp_path, '### a\n- 已處理：\n'.encode())
    (tmp_path / 'a.png').write_bytes(b'img')
    plan = plan_image_sync(p, tmp_path)
    p.write_bytes(p.read_bytes() + b'external change')
    with pytest.raises(SpecError):
        apply_image_sync(p, plan)
