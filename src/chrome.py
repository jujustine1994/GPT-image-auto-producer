"""擴充功能沒連上且 Chrome 沒開時，自動用使用者自己的 Chrome 設定檔開 Chrome。

一般啟動（不開遠端除錯），等同使用者自己點開 Chrome；擴充功能會在 Chrome 啟動時自己連回來。
挑設定檔與縮小啟動的做法來自 Civit Helper 的 daily_chrome.py。
"""
import ctypes
import json
import os
import re
import subprocess
import threading
from ctypes import wintypes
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
    """要開哪個設定檔：裝了這個擴充功能的（Default、Profile 1…）；找不到或還沒配對就用上次使用的。

    多設定檔的人直接開 chrome.exe 會跳「選擇設定檔」視窗，擴充功能就不會啟動
    （Civit run_id=31：沒指定設定檔，卡在選擇視窗 110 秒）。
    """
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
    for name in profiles if extension_id else []:
        for prefs in ("Secure Preferences", "Preferences"):
            try:
                if extension_id in (user_data / name / prefs).read_text(encoding="utf-8", errors="ignore"):
                    return name
            except OSError:
                continue
    return last_used if last_used in profiles else None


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
                  is_running=chrome_running, start=start_chrome, user_data=None, log=None) -> str:
    """回傳 connected / running / launched / not_found；log 記下開了哪個設定檔。"""
    if connected:
        return "connected"
    if not should_launch(connected, is_running()):
        return "running"
    path = find_chrome(candidates)
    if path is None:
        return "not_found"
    profile = extension_profile(extension_id, user_data)
    start(launch_command(path, profile))
    if log:
        log(f"chrome started minimized profile={profile or '(none)'}")
    return "launched"


# ---- 工具視窗：Win32 縮小 ----
# 擴充功能端 chrome.windows.update(state:'minimized') 在 Windows 上實測無效：Chrome 自己認為已縮小，
# 實際視窗一直是還原狀態（Civit 2026-10-20 run_id=35，IsIconic 一直 False）。所以由 Python 縮小。

def minimize_windows(hwnds) -> None:
    """縮小且不搶焦點；已縮小或已消失的視窗略過。"""
    user32 = ctypes.windll.user32
    for hwnd in hwnds:
        if user32.IsWindow(hwnd) and not user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)


def chrome_windows() -> list[int]:
    """屬於 chrome.exe 的可見頂層視窗。"""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                buffer = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(len(buffer))
                if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) \
                        and buffer.value.lower().endswith("\\chrome.exe"):
                    found.append(hwnd)
            finally:
                kernel32.CloseHandle(handle)
        return True

    user32.EnumWindows(collect, 0)
    return found


class ToolWindows:
    """追蹤「開分頁指令執行期間新冒出來的 Chrome 視窗」並負責縮小；使用者原本的視窗永遠不碰。

    用法：tab = windows.track(lambda: bridge.command("openTab"))，之後每次導航完 windows.minimize()。
    """

    def __init__(self, list_windows=None, minimize=None, interval: float = 0.2):
        self.list_windows = list_windows or chrome_windows
        self._minimize = minimize or minimize_windows
        self.interval = interval
        self.windows: list[int] = []
        self._lock = threading.Lock()

    def _collect(self, before: set) -> None:
        with self._lock:
            for hwnd in self.list_windows():
                if hwnd not in before and hwnd not in self.windows:
                    self.windows.append(hwnd)
            current = list(self.windows)
        self._minimize(current)

    def track(self, action):
        before = set(self.list_windows())
        done = threading.Event()

        def watch():
            while not done.wait(self.interval):
                self._collect(before)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            return action()
        finally:
            done.set()
            watcher.join(timeout=2)
            self._collect(before)

    def minimize(self) -> None:
        with self._lock:
            current = list(self.windows)
        try:
            self._minimize(current)
        except OSError:
            pass  # 縮不了不影響產圖
