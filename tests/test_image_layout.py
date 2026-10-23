import json
import pytest
from jobs import QueueRow, build_jobs, output_path, READY


def section(tag, base='無', done=''):
    return f'### {tag}\n- 出場人物：無\n- 底圖：{base}\n- 已處理：{done}\n\n```prompt\ntest\n```\n'


def test_optional_layout_routes_output_and_finds_moved_jpeg_base(tmp_path):
    out = tmp_path / 'out'
    out.mkdir()
    target = out / 'main/ch01'
    target.mkdir(parents=True)
    base = target / 'cg ch01_01.jpg'
    base.write_bytes(b'existing')
    (out / 'image-layout.json').write_text(json.dumps({'version': 1, 'paths': {'cg ch01_01': 'main/ch01', 'cg ch01_01b': 'main/ch01'}}))
    md = tmp_path / 'cg.md'
    md.write_text(section('cg ch01_01', done='true') + section('cg ch01_01b', base='cg ch01_01'), encoding='utf-8')
    jobs, errors = build_jobs([QueueRow(md_path=str(md), out_dir=str(out))], '')
    assert errors == []
    job = jobs[1]
    assert job.status == READY
    assert job.images == [base]
    assert output_path(job) == target / 'cg ch01_01b.png'


@pytest.mark.parametrize('paths', [{'cg ch01_01': '../escape'}, {}])
def test_invalid_or_incomplete_layout_stops_row_before_generation(tmp_path, paths):
    out = tmp_path / 'out'
    out.mkdir()
    (out / 'image-layout.json').write_text(json.dumps({'version': 1, 'paths': paths}))
    md = tmp_path / 'cg.md'
    md.write_text(section('cg ch01_01'), encoding='utf-8')
    jobs, errors = build_jobs([QueueRow(md_path=str(md), out_dir=str(out))], '')
    assert jobs == []
    assert errors == ['row 1: row_error:layout_invalid']


def test_ambiguous_base_stops_before_generation(tmp_path):
    out = tmp_path / 'out'
    out.mkdir()
    target = out / 'chapter'
    target.mkdir()
    for ext in ('.png', '.jpg'):
        (target / ('cg a' + ext)).write_bytes(b'base')
    (out / 'image-layout.json').write_text(json.dumps({'version': 1, 'paths': {'cg a': 'chapter', 'cg b': 'chapter'}}))
    md = tmp_path / 'cg.md'
    md.write_text(section('cg a', done='true') + section('cg b', base='cg a'), encoding='utf-8')
    assert build_jobs([QueueRow(md_path=str(md), out_dir=str(out))], '') == ([], ['row 1: row_error:layout_invalid'])


def test_save_image_creates_routed_directory(tmp_path):
    import io
    from PIL import Image
    from imaging import save_png
    data = io.BytesIO()
    Image.new('RGB', (2, 2)).save(data, format='PNG')
    destination = tmp_path / 'new/chapter/cg a.png'
    save_png(data.getvalue(), destination)
    assert destination.is_file()
