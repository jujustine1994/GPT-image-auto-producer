"""擴充功能沒連上且 Chrome 沒開時，自動用使用者自己的 Chrome 設定檔開 Chrome。

一般啟動（不開遠端除錯），等同使用者自己點開 Chrome；擴充功能會在 Chrome 啟動時自己連回來。
挑設定檔與縮小啟動的做法來自 Civit Helper 的 daily_chrome.py。
"""
import json
import os
import re
import subprocess
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
SW_SHOWMINNOACTIVE = 7  # 縮小且不搶焦點
_ORIGIN_RE = re.compile(r"chrome-extension://([a-p]{32})")


def default_candidates() -> list[Path]:
    paths = []
    for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            paths.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    return paths


def find_chrome(candidates=None) -> Path | None:
    for path in candidates if candidates is not None else default_candidates():
        if Path(path).is_file():
            return Path(path)
    return None


def chrome_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"], capture_output=True,
                             text=True, creationflags=CREATE_NO_WINDOW, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return True  # 查不到就當作開著，寧可不開也不要多開一個視窗
    return "chrome.exe" in out.lower()


def paired_extension_id(runtime: Path) -> str | None:
    """配對過的擴充功能 ID（未封裝擴充功能的 ID 依資料夾路徑而定，不能寫死）。"""
    try:
        origin = json.loads((Path(runtime) / "extension-pair.json").read_text(encoding="utf-8"))["origin"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    m = _ORIGIN_RE.fullmatch(origin) if isinstance(origin, str) else None
    return m.group(1) if m else None


def extension_profile(extension_id: str | None, user_data=None) -> str | None:
    """找出裝了這個擴充功能的設定檔資料夾名（Default、Profile 1…），優先看上次使用的。

    多設定檔的人直接開 chrome.exe 會跳「選擇設定檔」視窗，擴充功能就不會啟動。
    """
    if not extension_id:
        return None
    user_data = Path(user_data or Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data")
    try:
        state = json.loads((user_data / "Local State").read_text(encoding="utf-8"))
        profiles = list(state["profile"]["info_cache"])
        last_used = state["profile"].get("last_used")
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if last_used in profiles:
        profiles.remove(last_used)
        profiles.insert(0, last_used)
    for name in profiles:
        for prefs in ("Secure Preferences", "Preferences"):
            try:
                if extension_id in (user_data / name / prefs).read_text(encoding="utf-8", errors="ignore"):
                    return name
            except OSError:
                continue
    return None


def launch_command(path: Path, profile: str | None) -> list[str]:
    return [str(path)] + ([f"--profile-directory={profile}"] if profile else [])


def start_chrome(command: list[str]) -> None:
    # 縮小開啟、不搶焦點：使用者可能正在打字
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = SW_SHOWMINNOACTIVE
    subprocess.Popen(command, startupinfo=info, close_fds=True)


def should_launch(connected: bool, running: bool) -> bool:
    return not connected and not running


def ensure_chrome(connected: bool, extension_id: str | None = None, candidates=None,
                  is_running=chrome_running, start=start_chrome, user_data=None) -> str:
    """回傳 connected / running / launched / not_found。"""
    if connected:
        return "connected"
    if not should_launch(connected, is_running()):
        return "running"
    path = find_chrome(candidates)
    if path is None:
        return "not_found"
    start(launch_command(path, extension_profile(extension_id, user_data)))
    return "launched"
