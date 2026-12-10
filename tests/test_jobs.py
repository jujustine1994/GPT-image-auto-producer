import pytest

from jobs import FAILED, READY, SKIPPED, QueueRow, build_jobs, find_ref, output_path


def section(tag, cast="無", base="無", done="", status="", prompt="畫一張圖"):
    return (f"### {tag}\n- 參考圖片：{cast}\n- 底圖：{base}\n- 已處理：{done}\n"
            f"- 狀態：{status}\n\n```prompt\n{prompt}\n```\n\n")


@pytest.fixture
def env(tmp_path):
    ref = tmp_path / "ref"
    out = tmp_path / "out"
    ref.mkdir()
    out.mkdir()
    return tmp_path, ref, out


def make_row(tmp_path, out, body, name="cg.md", ref_dir=""):
    md = tmp_path / name
    md.write_text(body, encoding="utf-8")
    return QueueRow(enabled=True, md_path=str(md), out_dir=str(out), ref_dir=ref_dir)


def by_tag(jobs):
    return {j.tag: j for j in jobs}


@pytest.mark.parametrize("count,limit,status", [(2, 3, READY), (3, 3, SKIPPED), (4, 3, SKIPPED), (9, 0, READY)])
def test_failure_threshold(env, count, limit, status):
    tmp, ref, out = env
    body = section("a").replace("- 已處理：\n", f"- 已處理：\n- 失敗次數：{count}\n")
    row = make_row(tmp, out, body)
    jobs, errors = build_jobs([row], str(ref), failure_limit=limit)
    assert not errors
    assert jobs[0].status == status
    if status == SKIPPED:
        assert jobs[0].reason == "failure_limit"


def test_invalid_failure_count_blocks_job(env):
    tmp, ref, out = env
    row = make_row(tmp, out, section("a").replace("- 已處理：\n", "- 已處理：\n- 失敗次數：oops\n"))
    jobs, _ = build_jobs([row], str(ref))
    assert (jobs[0].status, jobs[0].reason) == (FAILED, "invalid_failure_count")


def test_ready_job_with_refs_in_order(env):
    tmp, ref, out = env
    (ref / "lido base.png").write_bytes(b"x")
    (ref / "tirana dressed.jpg").write_bytes(b"x")
    row = make_row(tmp, out, section("cg a", cast="lido base、tirana dressed；備註"))
    jobs, errors = build_jobs([row], str(ref))
    assert errors == []
    j = jobs[0]
    assert j.status == READY and j.reason is None
    assert j.images == [ref / "lido base.png", ref / "tirana dressed.jpg"]
    assert j.prompt == "畫一張圖"
    assert output_path(j) == out / "cg a.png"


def test_ref_lookup_is_case_sensitive(env):
    tmp, ref, out = env
    (ref / "Tirana dressed.png").write_bytes(b"x")
    row = make_row(tmp, out, section("cg a", cast="tirana dressed"))
    j = build_jobs([row], str(ref))[0][0]
    assert j.status == FAILED and j.reason == "missing_ref:tirana dressed"


def test_find_ref_extension_order(env):
    _, ref, _ = env
    (ref / "x y.webp").write_bytes(b"x")
    assert find_ref(ref, "x y") == ref / "x y.webp"
    assert find_ref(ref, "nope") is None


def test_find_ref_case_insensitive_extension_and_priority(env):
    tmp, ref, out = env
    (ref / "hero.JPG").write_bytes(b"x")
    assert find_ref(ref, "hero") == ref / "hero.JPG"
    (ref / "hero.PNG").write_bytes(b"x")
    assert find_ref(ref, "hero") == ref / "hero.PNG"
    (ref / "extra.gif").write_bytes(b"x")
    assert find_ref(ref, "extra") == ref / "extra.gif"
    (out / "base shot.JPG").write_bytes(b"x")
    row = make_row(tmp, out, section("base shot", done="true") + section("next shot", base="base shot"))
    j = by_tag(build_jobs([row], str(ref))[0])["next shot"]
    assert j.status == READY and j.images == [out / "base shot.JPG"]


def test_same_stem_images_all_attached(env):
    tmp, ref, out = env
    for name in ("product.png", "product.JPG", "product.webp", "product.gif",
                 "product.bmp", "product.tiff", "product.txt", "Product.png"):
        (ref / name).write_bytes(b"x")
    (ref / "product.jpeg").mkdir()
    row = make_row(tmp, out, section("a", cast="product、product"))
    jobs, errors = build_jobs([row], str(ref))
    assert not errors and jobs[0].status == READY
    assert [p.name for p in jobs[0].images] == [
        "product.JPG", "product.bmp", "product.gif", "product.png",
        "product.tiff", "product.webp"]


def test_legacy_field_is_not_used(env):
    tmp, ref, out = env
    row = make_row(tmp, out, section("a", cast="missing").replace("參考圖片", "出場人物"))
    jobs, errors = build_jobs([row], str(ref))
    assert not errors and jobs[0].images == []


def test_base_first_when_exists(env):
    tmp, ref, out = env
    (ref / "lido base.png").write_bytes(b"x")
    (out / "cg a.png").write_bytes(b"x")
    row = make_row(tmp, out, section("cg a", done="true") + section("cg b", cast="lido base", base="cg a"))
    j = by_tag(build_jobs([row], str(ref))[0])["cg b"]
    assert j.status == READY
    assert j.images == [out / "cg a.png", ref / "lido base.png"]


def test_base_missing_is_skipped(env):
    tmp, ref, out = env
    row = make_row(tmp, out, section("cg a") + section("cg b", base="cg a"))
    j = by_tag(build_jobs([row], str(ref))[0])["cg b"]
    assert j.status == SKIPPED and j.reason == "base_missing"


def test_base_unknown_failed(env):
    tmp, ref, out = env
    row = make_row(tmp, out, section("cg b", base="cg zz"))
    j = build_jobs([row], str(ref))[0][0]
    assert j.status == FAILED and j.reason == "base_unknown"


def test_md_skip_reasons_propagate(env):
    tmp, ref, out = env
    body = (section("a", done="true") + section("b", status="待審") +
            section("c", prompt="") + section("d", cast="待填"))
    jobs = by_tag(build_jobs([make_row(tmp, out, body)], str(ref))[0])
    assert [(jobs[t].status, jobs[t].reason) for t in "abcd"] == [
        (SKIPPED, "processed"), (SKIPPED, "pending_review"),
        (SKIPPED, "empty_prompt"), (SKIPPED, "cast_tbd")]


def test_disabled_and_blank_rows_ignored(env):
    tmp, ref, out = env
    row = make_row(tmp, out, section("a"))
    row.enabled = False
    jobs, errors = build_jobs([row, QueueRow()], str(ref))
    assert jobs == [] and errors == []


def test_row_ref_dir_overrides_shared(env):
    tmp, ref, out = env
    other = tmp / "other"
    other.mkdir()
    (other / "p q.png").write_bytes(b"x")
    row = make_row(tmp, out, section("a", cast="p q"), ref_dir=str(other))
    j = build_jobs([row], str(ref))[0][0]
    assert j.status == READY and j.images == [other / "p q.png"]


def test_missing_md_file_marks_row_error(env):
    tmp, ref, out = env
    bad = QueueRow(enabled=True, md_path=str(tmp / "nope.md"), out_dir=str(out))
    good = make_row(tmp, out, section("a"))
    jobs, errors = build_jobs([bad, good], str(ref))
    assert errors == ["row 1: row_error:md_missing"]
    assert [j.tag for j in jobs] == ["a"] and jobs[0].row_index == 1


def test_duplicate_tag_row_error(env):
    tmp, ref, out = env
    row = make_row(tmp, out, section("a") + section("a"))
    jobs, errors = build_jobs([row], str(ref))
    assert jobs == [] and errors == ["row 1: row_error:duplicate_tag"]


def test_missing_out_dir_row_error(env):
    tmp, ref, out = env
    row = make_row(tmp, tmp / "no_out", section("a"))
    jobs, errors = build_jobs([row], str(ref))
    assert jobs == [] and errors == ["row 1: row_error:out_missing"]


def test_missing_ref_dir_row_error_only_when_needed(env):
    tmp, ref, out = env
    row = make_row(tmp, out, section("a", cast="x y"))
    jobs, errors = build_jobs([row], str(tmp / "no_ref"))
    assert jobs == [] and errors == ["row 1: row_error:ref_missing"]


def test_cast_none_no_images(env):
    tmp, ref, out = env
    j = build_jobs([make_row(tmp, out, section("a"))], "")[0][0]
    assert j.status == READY and j.images == []


def test_job_key_normalized(env):
    tmp, ref, out = env
    row = make_row(tmp, out, section("a"))
    row2 = QueueRow(enabled=True, md_path=row.md_path.upper(), out_dir=str(out))
    k1 = build_jobs([row], "")[0][0].key
    k2 = build_jobs([row2], "")[0][0].key
    assert k1 == k2


def test_missing_done_field_fails_before_submit(env):
    tmp, ref, out = env
    body = "### a\n- 參考圖片：無\n- 底圖：無\n\n```prompt\nx\n```\n"
    j = build_jobs([make_row(tmp, out, body)], str(ref))[0][0]
    assert j.status == FAILED and j.reason == "done_field_missing"


@pytest.mark.parametrize("tag", ["a/b", "x:y", "what?", "end."])
def test_invalid_filename_tag_fails(env, tag):
    tmp, ref, out = env
    body = (f"### {tag}\n- 參考圖片：無\n- 底圖：無\n- 已處理：\n\n```prompt\nx\n```\n")
    jobs = build_jobs([make_row(tmp, out, body)], str(ref))[0]
    assert jobs[0].status == FAILED and jobs[0].reason == "bad_tag"


def test_apply_selection_unchecks_and_rechecks(env):
    from jobs import UNCHECKED, apply_selection, is_selectable
    tmp, ref, out = env
    row = make_row(tmp, out, section("a") + section("b") + section("c", done="true"))
    jobs, _ = build_jobs([row], "")
    keys = by_tag(jobs)
    off = apply_selection(jobs, {keys["a"].key, keys["c"].key})
    got = by_tag(off)
    assert (got["a"].status, got["a"].reason) == (SKIPPED, UNCHECKED)
    assert got["b"].status == READY
    assert got["c"].reason == "processed"  # 本來就不跑的不受勾選影響
    assert [is_selectable(j) for j in off] == [True, True, False]
    back = by_tag(apply_selection(off, set()))
    assert (back["a"].status, back["a"].reason) == (READY, None)
