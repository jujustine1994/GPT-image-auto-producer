import json

import chrome

EXT = "a" * 32


def test_find_chrome_returns_first_existing(tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    assert chrome.find_chrome([tmp_path / "missing.exe", exe]) == exe


def test_find_chrome_none_when_missing(tmp_path):
    assert chrome.find_chrome([tmp_path / "missing.exe"]) is None


def test_should_launch_only_when_disconnected_and_not_running():
    assert chrome.should_launch(connected=False, running=False) is True
    # Chrome 已開但擴充功能還沒連上：等 alarm 喚醒，不要再開一個新視窗
    assert chrome.should_launch(connected=False, running=True) is False
    assert chrome.should_launch(connected=True, running=False) is False


def test_ensure_chrome_launches_when_needed(tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    started = []
    result = chrome.ensure_chrome(connected=False, candidates=[exe],
                                  is_running=lambda: False, start=started.append, user_data=tmp_path)
    assert result == "launched"
    assert started == [[str(exe)]]  # 讀不到任何設定檔資訊時，不帶參數


def make_user_data(tmp_path, last_used="Profile 1", with_ext="Profile 2"):
    (tmp_path / "Local State").write_text(json.dumps(
        {"profile": {"info_cache": {"Default": {}, "Profile 1": {}, "Profile 2": {}}, "last_used": last_used}}),
        encoding="utf-8")
    for name in ("Default", "Profile 1", "Profile 2"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "Preferences").write_text(EXT if name == with_ext else "{}", encoding="utf-8")
    return tmp_path


def test_extension_profile_finds_profile_with_extension(tmp_path):
    assert chrome.extension_profile(EXT, make_user_data(tmp_path)) == "Profile 2"


def test_extension_profile_none_without_state(tmp_path):
    assert chrome.extension_profile(EXT, tmp_path) is None


def test_extension_profile_falls_back_to_last_used(tmp_path):
    # 還沒配對（沒有 ID）時用上次使用的設定檔，總比跳出選擇視窗好（Civit run_id=31）
    user_data = make_user_data(tmp_path, last_used="Profile 1")
    assert chrome.extension_profile(None, user_data) == "Profile 1"
    assert chrome.extension_profile("b" * 32, user_data) == "Profile 1"


def test_tool_windows_minimizes_only_windows_opened_during_command():
    listed = [[1, 2], [1, 2, 7], [1, 2, 7]]
    minimized = []
    tw = chrome.ToolWindows(list_windows=lambda: listed.pop(0) if len(listed) > 1 else listed[0],
                            minimize=lambda hwnds: minimized.append(list(hwnds)), interval=0.01)
    assert tw.track(lambda: "result") == "result"
    assert tw.windows == [7]  # 使用者原本的視窗不碰
    assert minimized and all(set(m) <= {7} for m in minimized)
    tw.minimize()
    assert minimized[-1] == [7]


def test_ensure_chrome_opens_profile_that_has_extension(tmp_path):
    # 多設定檔的人直接開 chrome.exe 會跳「選擇設定檔」，擴充功能不會啟動
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    user_data = tmp_path / "ud"
    user_data.mkdir()
    started = []
    result = chrome.ensure_chrome(connected=False, extension_id=EXT, candidates=[exe], is_running=lambda: False,
                                  start=started.append, user_data=make_user_data(user_data))
    assert result == "launched"
    assert started == [[str(exe), "--profile-directory=Profile 2"]]


def test_paired_extension_id(tmp_path):
    assert chrome.paired_extension_id(tmp_path) is None
    (tmp_path / "extension-pair.json").write_text(
        json.dumps({"origin": "chrome-extension://" + EXT}), encoding="utf-8")
    assert chrome.paired_extension_id(tmp_path) == EXT


def test_ensure_chrome_reports_missing(tmp_path):
    result = chrome.ensure_chrome(connected=False, candidates=[tmp_path / "x.exe"],
                                  is_running=lambda: False, start=lambda p: None)
    assert result == "not_found"


def test_ensure_chrome_skips_when_running(tmp_path):
    started = []
    result = chrome.ensure_chrome(connected=False, candidates=[], is_running=lambda: True,
                                  start=started.append)
    assert result == "running"
    assert started == []
