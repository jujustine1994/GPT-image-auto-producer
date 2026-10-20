"""GPT 圖片產生器 — 進入點：banner → 單一執行鎖 → 本機橋接 → 主視窗。"""
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bridge import Bridge, BridgeError  # noqa: E402
from logger import PROJECT_ROOT, _write_log  # noqa: E402
from store import BusyError, RunLock  # noqa: E402


def show_cth_banner():
    b = "\033[90m"   # 邊框：深灰
    c = "\033[96m"   # CTH 字母：亮青
    y = "\033[93m"   # 署名：金黃
    r = "\033[0m"    # reset

    print(f"{b}/*  ================================  *\\{r}")
    print(f"{b} *                                    *{r}")
    print(f"{b} *    {c}██████╗████████╗██╗  ██╗{b}        *{r}")
    print(f"{b} *   {c}██╔════╝   ██║   ██║  ██║{b}        *{r}")
    print(f"{b} *   {c}██║        ██║   ███████║{b}        *{r}")
    print(f"{b} *   {c}██║        ██║   ██╔══██║{b}        *{r}")
    print(f"{b} *   {c}╚██████╗   ██║   ██║  ██║{b}        *{r}")
    print(f"{b} *    {c}╚═════╝   ╚═╝   ╚═╝  ╚═╝{b}        *{r}")
    print(f"{b} *                                    *{r}")
    print(f"{b} *          {y}created by CTH{b}            *{r}")
    print(f"{b}\\*  ================================  */{r}")
    print()


def _error_box(title, message):
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(title, message)
    root.destroy()


def main():
    try:
        show_cth_banner()
    except UnicodeEncodeError:
        pass
    import gui
    try:
        with RunLock(Path(PROJECT_ROOT) / "runtime" / "run.lock"):
            try:
                with Bridge() as bridge:
                    gui.run(bridge)
            except BridgeError as e:
                _write_log(f"bridge start failed -> {e.code}", "ERROR")
                _error_box("無法啟動", str(e))
                return 1
    except BusyError:
        _error_box("已經在執行", "GPT 圖片產生器已經開著了（看看工作列）。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
