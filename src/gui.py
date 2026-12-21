"""GPT 圖片產生器 — tkinter 主視窗（唯一操作介面）。

業務邏輯在 jobs / runner / profiles；這裡只管畫面與把使用者操作轉給 runner。
"""
import ctypes
import os
import queue
import math
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk

import chrome
from jobs import QueueRow, apply_selection, build_jobs, is_selectable
from logger import PROJECT_ROOT, _write_log
from mdspec import SpecError, apply_image_sync, plan_image_sync
from profiles import (ROW_COUNT, Profile, delete_profile, get_last, list_profiles, load_profile,
                      clean_path, normalize, save_profile, set_last)
from runner import Runner
from store import Store
from start_time import resolve_start_time
from texts import STATE_TEXT, STATUS_TEXT, needs_user_text, reason_text, row_error_text
from wiro import MODELS, WiroClient, WiroError, load_keys, model_params, save_keys
from wiro_runner import WiroRunner

try:  # 高 DPI 感知（需在 Tk() 前呼叫）
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass
try:  # 工作列用工具自己的 icon，不歸到 pythonw 底下
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CTH.GPTImageProducer")
except Exception:
    pass

F =("Microsoft JhengHei", 12)       # 主要文字
FS = ("Microsoft JhengHei", 11)      # 次要／說明文字／status bar
FB = ("Microsoft JhengHei", 12, "bold")
FM = ("Consolas", 12)                # monospace / log 區

APP_TITLE = "GPT 圖片產生器"
PROFILES_DIR = Path(PROJECT_ROOT) / "profiles"
RUNTIME_DIR = Path(PROJECT_ROOT) / "runtime"
STATE_DB = RUNTIME_DIR / "state.db"
DEFAULT_PROFILE = "預設"
STATUS_COLORS = {"neutral": "gray", "ok": "#2E7D32", "error": "#C62828"}
CONNECT_WAIT_SEC = 45  # 按開始時等擴充功能連線的上限（MV3 alarm 最慢 30 秒喚醒一次）
MODE_LABELS = {"gpt": "GPT mode", "grok": "Grok mode", "gemini": "Gemini mode"}
ENGINES = ("web", "wiro")  # 分頁順序：網頁生圖、Wiro API
START_LABELS = {"now": "立即執行", "delay": "倒數開始", "clock": "指定時間"}


class ToolApp:
    def __init__(self, root: tk.Tk, bridge):
        self.root = root
        self.bridge = bridge
        self.root.title(APP_TITLE)
        self.events: queue.Queue = queue.Queue()
        self.runner: Runner | None = None
        self.store = Store(STATE_DB)
        self.profile_name = None
        self._loading = False
        self._save_job = None
        self._paused = False
        self._lockable = []
        self._connect_deadline = None
        self._scheduled_at = None
        self._schedule_after = None
        self._excluded: set[str] = set()  # 狀態清單取消勾選的 job key；只在這次開著工具時有效
        self._jobs = []                   # 狀態清單目前顯示的段落（已套用勾選）
        self._errors = []
        self._path_entries = []           # 路徑輸入框（預設顯示最右側檔名／資料夾）

        self._apply_fonts()
        self._build_ui()
        self._load_initial_profile()
        self._poll_queue()
        self._poll_connection()
        self.root.after(1500, self._auto_open_chrome)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---- 自動開 Chrome ----

    def _auto_open_chrome(self) -> str:
        result = chrome.ensure_chrome(self.bridge.connected(),
                                      chrome.paired_extension_id(Path(PROJECT_ROOT) / "runtime"),
                                      log=_write_log)
        if result == "launched" and self._scheduled_at is None:
            self.status_var.set("已自動開啟 Chrome，等待擴充功能連線…")
        elif result == "not_found" and self._scheduled_at is None:
            self.status_var.set("找不到 Chrome，請自己打開 Chrome")
            _write_log("chrome not found", "WARN")
        return result

    # ---- 外觀 ----

    def _apply_fonts(self):
        from tkinter import font as tkfont
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            tkfont.nametofont(name).configure(family="Microsoft JhengHei", size=12)
        style = ttk.Style()
        for w in ("TButton", "TEntry", "TCombobox", "TLabel", "TCheckbutton", "TSpinbox"):
            style.configure(w, font=F)
        style.configure("TLabelframe.Label", font=FB, foreground="#1A6BAF")
        # 列高依字高算：固定 26 在 200% 縮放下會把字切掉
        style.configure("Treeview", font=FS, rowheight=tkfont.Font(font=FS).metrics("linespace") + 8)
        style.configure("Treeview.Heading", font=FS)
        # 佇列每列的小按鈕：預設 padding 會把 10 列撐到超過小螢幕高度
        style.configure("Row.TButton", font=FS, padding=(2, 0))
        # 生圖方式分頁：Windows 原生分頁畫不出底色，改用 default 主題的 tab 元件才吃得到顏色
        try:
            style.element_create("Engine.Notebook.tab", "from", "default")
        except tk.TclError:
            pass
        style.layout("Engine.TNotebook.Tab", [("Engine.Notebook.tab", {"sticky": "nswe", "children": [
            ("Notebook.padding", {"side": "top", "sticky": "nswe", "children": [
                ("Notebook.label", {"side": "top", "sticky": ""})]})]})])
        style.configure("Engine.TNotebook.Tab", font=FB, padding=(14, 5), background="#C9DCEF",
                        foreground="#1A3D5C", bordercolor="#7A9CC0")
        style.map("Engine.TNotebook.Tab",
                  background=[("selected", "#1A6BAF"), ("disabled", "#E4E4E4"), ("active", "#A9C7E6")],
                  foreground=[("selected", "white"), ("disabled", "#9A9A9A")])

        # 設定視窗主分頁標籤（有底色與外框線）
        try:
            style.element_create("Settings.Notebook.tab", "from", "default")
        except tk.TclError:
            pass
        style.layout("Settings.TNotebook.Tab", [("Settings.Notebook.tab", {"sticky": "nswe", "children": [
            ("Notebook.padding", {"side": "top", "sticky": "nswe", "children": [
                ("Notebook.label", {"side": "top", "sticky": ""})]})]})])
        style.configure("Settings.TNotebook.Tab", font=FB, padding=(18, 6), background="#C9DCEF",
                        foreground="#1A3D5C", bordercolor="#7A9CC0")
        style.map("Settings.TNotebook.Tab",
                  background=[("selected", "#1A6BAF"), ("active", "#A9C7E6")],
                  foreground=[("selected", "white")])

        # 設定視窗子分頁標籤（各模型標籤）
        try:
            style.element_create("SubSettings.Notebook.tab", "from", "default")
        except tk.TclError:
            pass
        style.layout("SubSettings.TNotebook.Tab", [("SubSettings.Notebook.tab", {"sticky": "nswe", "children": [
            ("Notebook.padding", {"side": "top", "sticky": "nswe", "children": [
                ("Notebook.label", {"side": "top", "sticky": ""})]})]})])
        style.configure("SubSettings.TNotebook.Tab", font=F, padding=(14, 5), background="#E2E8F0",
                        foreground="#2D3748", bordercolor="#94A3B8")
        style.map("SubSettings.TNotebook.Tab",
                  background=[("selected", "#2B4C7E"), ("active", "#CBD5E1")],
                  foreground=[("selected", "white")])

    # ---- 版面 ----

    def _build_ui(self):
        pad = {"padx": 12, "pady": 4}
        root = self.root
        root.columnconfigure(0, weight=1)

        # 頂列：設定檔＋連線燈
        top = ttk.Frame(root)
        top.grid(row=0, column=0, sticky="ew", **pad)
        ttk.Label(top, text="專案設定檔：").pack(side="left")
        self.profile_var = tk.StringVar()
        self.cmb_profile = ttk.Combobox(top, textvariable=self.profile_var, state="readonly", width=18, font=F)
        self.cmb_profile.pack(side="left")
        self.cmb_profile.bind("<<ComboboxSelected>>", lambda e: self._switch_profile(self.profile_var.get()))
        b1 = ttk.Button(top, text="另存新設定檔", command=self._save_as)
        b1.pack(side="left", padx=(8, 0))
        b2 = ttk.Button(top, text="刪除", command=self._delete_profile)
        b2.pack(side="left", padx=(4, 0))
        self._lockable += [self.cmb_profile, b1, b2]
        self._profile_widgets = [self.cmb_profile, b1, b2]  # 跑的期間（含暫停）都不能切換設定檔
        self.lbl_conn = ttk.Label(top, text="● 擴充功能未連線", foreground=STATUS_COLORS["error"], font=FS)
        self.lbl_conn.pack(side="right")
        ttk.Button(top, text="需求格式說明", command=self._show_format_help).pack(side="left", padx=(12, 0))
        btn_settings = ttk.Button(top, text="設定...", command=self._show_settings_dialog)
        btn_settings.pack(side="left", padx=(8, 0))
        self._lockable.append(btn_settings)

        # 生圖模式與共用參考圖資料夾
        settings = ttk.Frame(root)
        settings.grid(row=1, column=0, sticky="ew", **pad)
        # 生圖方式分頁：佇列、狀態清單、執行紀錄放在分頁外面兩邊共用；同一時間只能跑一邊
        self.nb = ttk.Notebook(root, style="Engine.TNotebook")
        self.nb.grid(row=3, column=0, sticky="ew", **pad)
        self.web_tab = ttk.Frame(self.nb, padding=6)
        self.wiro_tab = ttk.Frame(self.nb, padding=6)
        self.nb.add(self.web_tab, text=" 網頁生圖 ")
        self.nb.add(self.wiro_tab, text=" Wiro API ")
        self.nb.bind("<<NotebookTabChanged>>", lambda e: (self._update_mode_ui(), self._schedule_save()))
        mode = ttk.Frame(self.web_tab)
        mode.pack(fill="x", pady=(0, 6))
        ttk.Label(mode, text="生圖模式：").pack(side="left")
        self.mode_var = tk.StringVar(value=MODE_LABELS["gpt"])
        self.cmb_mode = ttk.Combobox(mode, textvariable=self.mode_var, state="readonly",
                                     values=list(MODE_LABELS.values()), width=12, font=F)
        self.cmb_mode.pack(side="left")
        self.lbl_mode_hint = ttk.Label(mode, font=FS)
        self.lbl_mode_hint.pack(side="left", padx=(10, 0))
        self._lockable.append(self.cmb_mode)
        self._profile_widgets.append(self.cmb_mode)  # 暫停／停止等待中也不能切換模式
        ref = ttk.Frame(settings)
        ref.pack(fill="x")
        ttk.Label(ref, text="共用人物參考圖資料夾：").pack(side="left")
        self.shared_ref_var = tk.StringVar()
        e = ttk.Entry(ref, textvariable=self.shared_ref_var, font=F)
        e.pack(side="left", fill="x", expand=True)
        self._bind_path_entry(e, self.shared_ref_var)
        b = ttk.Button(ref, text="選擇…", command=lambda e=e: self._pick_dir(self.shared_ref_var, e))
        b.pack(side="left", padx=(4, 0))
        self._lockable += [e, b]

        # 佇列表格
        qf = ttk.LabelFrame(root, text=" 佇列（由上往下跑，最多 10 組） ", padding=6)
        qf.grid(row=2, column=0, sticky="ew", **pad)
        self.sync_row_var = tk.IntVar(value=-1)
        self.btn_sync = ttk.Button(qf, text="同步圖片狀態", command=self._sync_image_status)
        self.btn_sync.grid(row=0, column=8, sticky="e")
        ttk.Label(qf, text="選取", font=FS).grid(row=0, column=9)
        for col, (text, weight) in enumerate([("#", 0), ("啟用", 0), ("MD 檔", 3), ("", 0),
                                              ("輸出資料夾", 3), ("", 0), ("參考圖（留空用共用）", 2), ("", 0)]):
            if text:
                ttk.Label(qf, text=text, font=FS).grid(row=0, column=col, sticky="w", padx=2)
            qf.columnconfigure(col, weight=weight)
        self.rows = []
        for i in range(ROW_COUNT):
            r = i + 1
            v = {"enabled": tk.BooleanVar(value=True), "md_path": tk.StringVar(),
                 "out_dir": tk.StringVar(), "ref_dir": tk.StringVar()}
            ttk.Label(qf, text=str(r), font=FS).grid(row=r, column=0, padx=2)
            widgets = [ttk.Checkbutton(qf, variable=v["enabled"])]
            widgets[0].grid(row=r, column=1)
            col = 2
            for key, picker in (("md_path", self._pick_md), ("out_dir", self._pick_dir), ("ref_dir", self._pick_dir)):
                ent = ttk.Entry(qf, textvariable=v[key], font=FS, width=24)
                ent.grid(row=r, column=col, sticky="ew", padx=2, pady=1)
                self._bind_path_entry(ent, v[key])
                btn = ttk.Button(qf, text="…", width=3, style="Row.TButton",
                                 command=lambda var=v[key], p=picker, e=ent: p(var, e))
                btn.grid(row=r, column=col + 1, padx=(0, 6))
                widgets += [ent, btn]
                col += 2
            ops = ttk.Frame(qf)
            ops.grid(row=r, column=col, sticky="w")
            for text, fn in (("↑", lambda i=i: self._move_row(i, -1)), ("↓", lambda i=i: self._move_row(i, 1)),
                             ("清除", lambda i=i: self._clear_row(i))):
                w = ttk.Button(ops, text=text, width=4 if text == "清除" else 2, style="Row.TButton", command=fn)
                w.pack(side="left")
                widgets.append(w)
            self._lockable += widgets
            ttk.Radiobutton(qf, variable=self.sync_row_var, value=i).grid(row=r, column=9)
            self.rows.append(v)

        # 節奏設定
        rf = ttk.LabelFrame(self.web_tab, text=" 節奏 ", padding=6)
        rf.pack(fill="x")
        self.tabs_var = tk.IntVar(value=2)
        self.delay_min_var = tk.IntVar(value=30)
        self.delay_max_var = tk.IntVar(value=90)
        self.limit_wait_var = tk.IntVar(value=60)
        self.timeout_var = tk.IntVar(value=10)
        self.followup_var = tk.StringVar()
        self.prompt_prefix_gpt_var = tk.StringVar(value="")
        self.prompt_prefix_grok_var = tk.StringVar(value="")
        self.prompt_prefix_gemini_var = tk.StringVar(value="")
        self.r18_retry_limit_var = tk.IntVar(value=3)
        self.failure_limit_var = tk.IntVar(value=3)
        self.breaker_min_var = tk.IntVar(value=10)
        self.breaker_rounds_var = tk.IntVar(value=1)
        self.r18_retry_text_var = tk.StringVar(value=Profile().r18_retry_text)
        self.r18_keywords_var = tk.StringVar(value=Profile().r18_keywords)
        self.limit_keywords_var = tk.StringVar(value=Profile().limit_keywords)
        # 不設實際上限（使用者要求）；數字框的 to 只是上下箭頭的範圍，也可以直接打字
        big = 10 ** 6
        specs = [("同時分頁", self.tabs_var, 1, big), ("間隔最短(秒)", self.delay_min_var, 0, big),
                 ("最長(秒)", self.delay_max_var, 0, big), ("上限等待(分)", self.limit_wait_var, 1, big),
                 ("單張逾時(分)", self.timeout_var, 1, big)]
        # 補送文字統一在設定彈窗編輯，主畫面只保留節奏數字。
        line1 = ttk.Frame(rf)
        line1.pack(fill="x")
        for text, var, lo, hi in specs:
            ttk.Label(line1, text=text).pack(side="left", padx=(6, 2))
            sp = ttk.Spinbox(line1, from_=lo, to=hi, textvariable=var, width=5, font=F)
            sp.pack(side="left")
            self._lockable.append(sp)
        self._build_wiro_tab(self.wiro_tab)

        # 單次預約與操作按鈕
        actions = ttk.Frame(root)
        actions.grid(row=4, column=0, sticky="ew", **pad)
        schedule = ttk.Frame(actions)
        schedule.pack(fill="x", pady=(0, 6))
        ttk.Label(schedule, text="執行方式：").pack(side="left")
        self.start_mode_var = tk.StringVar(value=START_LABELS["now"])
        self.start_delay_var = tk.StringVar(value="60")
        self.start_clock_var = tk.StringVar(value="03:00")
        self.cmb_start_mode = ttk.Combobox(schedule, textvariable=self.start_mode_var,
                                          values=list(START_LABELS.values()), state="readonly", width=10)
        self.cmb_start_mode.pack(side="left")
        self.delay_frame = ttk.Frame(schedule)
        self.delay_input = ttk.Spinbox(self.delay_frame, from_=1, to=10 ** 6,
                                      textvariable=self.start_delay_var, width=6)
        self.delay_input.pack(side="left", padx=(8, 4))
        ttk.Label(self.delay_frame, text="分鐘後").pack(side="left")
        self.clock_frame = ttk.Frame(schedule)
        self.clock_input = ttk.Entry(self.clock_frame, textvariable=self.start_clock_var, width=7)
        self.clock_input.pack(side="left", padx=(8, 4))
        ttk.Label(self.clock_frame, text="（03:00 或 0300；已過則明天）").pack(side="left")
        self._lockable += [self.cmb_start_mode, self.delay_input, self.clock_input]
        self._profile_widgets += [self.cmb_start_mode, self.delay_input, self.clock_input]
        order_frame = ttk.Frame(schedule)
        order_frame.pack(side="right")
        ttk.Label(order_frame, text="生圖順序：").pack(side="left")
        self.order_var = tk.StringVar(value="依序")
        self.order_combo = ttk.Combobox(order_frame, textvariable=self.order_var,
                                       values=("依序", "隨機"), state="readonly", width=6)
        self.order_combo.pack(side="left")
        self._lockable.append(self.order_combo)
        bf = ttk.Frame(actions)
        bf.pack()
        self.btn_scan = ttk.Button(bf, text="掃描", command=self._scan, width=10)
        self.btn_start = ttk.Button(bf, text="▶ 開始", command=self._request_start, width=10)
        self.btn_cancel_schedule = ttk.Button(bf, text="取消預約", command=self._cancel_schedule,
                                               width=10, state="disabled")
        self.btn_pause = ttk.Button(bf, text="暫停", command=self._toggle_pause, width=10, state="disabled")
        self.btn_stop = ttk.Button(bf, text="停止", command=self._stop, width=10, state="disabled")
        self.btn_resume_limit = ttk.Button(bf, text="立即恢復", command=self._resume_limit, width=10, state="disabled")
        for b in (self.btn_scan, self.btn_start, self.btn_cancel_schedule,
                  self.btn_pause, self.btn_stop, self.btn_resume_limit):
            b.pack(side="left", padx=4, ipady=4)

        # 狀態清單（左）＋ log（右）並排，省下垂直空間
        bottom = ttk.Frame(root)
        bottom.grid(row=5, column=0, sticky="nsew", **pad)
        root.rowconfigure(5, weight=1)
        bottom.columnconfigure(0, weight=3)
        bottom.columnconfigure(1, weight=2)
        bottom.rowconfigure(0, weight=1)
        lf = ttk.LabelFrame(bottom, text=" 狀態清單 ", padding=6)
        lf.grid(row=0, column=0, sticky="nsew")
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(1, weight=1)
        self.lbl_summary = ttk.Label(lf, text="按「掃描」查看會跑哪些圖", font=FS)
        self.lbl_summary.grid(row=0, column=0, sticky="w")
        cols = ("run", "no", "md", "tag", "status", "reason")
        self.tree = ttk.Treeview(lf, columns=cols, show="headings", height=5)
        for c, text, w in (("run", "跑", 36), ("no", "#", 40), ("md", "MD", 140), ("tag", "tag（檔名）", 200),
                           ("status", "狀態", 80), ("reason", "原因", 320)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, stretch=c in ("tag", "reason"), anchor="center" if c in ("run", "no") else "w")
        self.tree.bind("<Button-1>", self._on_tree_click)
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        sb.grid(row=1, column=1, sticky="ns")
        pick = ttk.Frame(lf)
        pick.grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(pick, text="從第").pack(side="left")
        self.start_from_var = tk.IntVar(value=1)
        self.start_from_input = ttk.Spinbox(pick, from_=1, to=10 ** 6, textvariable=self.start_from_var, width=5)
        self.start_from_input.pack(side="left", padx=4)
        ttk.Label(pick, text="張開始").pack(side="left")
        self.btn_start_from = ttk.Button(pick, text="套用", command=self._select_from, width=6)
        self.btn_start_from.pack(side="left", padx=(6, 2))
        self.btn_select_all = ttk.Button(pick, text="全選", command=self._select_all, width=6)
        self.btn_select_all.pack(side="left", padx=2)
        ttk.Label(pick, text="　本次最多跑").pack(side="left")
        self.max_jobs_var = tk.IntVar(value=0)
        self._applied_max_jobs = 0
        self.max_jobs_input = ttk.Spinbox(pick, from_=0, to=10 ** 6, textvariable=self.max_jobs_var, width=5)
        self.max_jobs_input.pack(side="left", padx=4)
        ttk.Label(pick, text="張（0＝不限）").pack(side="left")
        self.btn_apply_max_jobs = ttk.Button(pick, text="套用", command=self._apply_max_jobs, width=6)
        self.btn_apply_max_jobs.pack(side="left", padx=(6, 4))
        self.lbl_max_jobs_status = ttk.Label(pick, font=FS)
        self.lbl_max_jobs_status.pack(side="left")
        self.max_jobs_input.bind("<Return>", self._apply_max_jobs)
        self.max_jobs_var.trace_add("write", lambda *_: self._refresh_max_jobs_status())
        self._refresh_max_jobs_status()
        self._lockable += [self.max_jobs_input, self.btn_apply_max_jobs]
        ttk.Label(lf, text="（點「跑」欄可勾選／取消；暫停時可改，按繼續生效）",
                  font=FS, foreground=STATUS_COLORS["neutral"]).grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 0))
        self._lockable += [self.start_from_input, self.btn_start_from, self.btn_select_all]

        # log
        logf = ttk.LabelFrame(bottom, text=" 執行紀錄 ", padding=6)
        logf.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        logf.columnconfigure(0, weight=1)
        logf.rowconfigure(0, weight=1)
        self.log_text = scrolledtext.ScrolledText(logf, height=5, width=30, state="disabled", font=FS,
                                                  bg="#F4F4F4", fg="#333333", wrap="word")
        self.log_text.grid(row=0, column=0, sticky="nsew")

        # status bar
        self.status_var = tk.StringVar(value="就緒")
        self.lbl_status = tk.Label(root, textvariable=self.status_var, anchor="w", font=FS, fg=STATUS_COLORS["neutral"])
        self.lbl_status.grid(row=7, column=0, sticky="ew", padx=12, pady=(0, 8))

        for var in self._all_vars():
            var.trace_add("write", lambda *_: self._schedule_save())
        self.mode_var.trace_add("write", lambda *_: self._update_mode_ui())
        self._update_mode_ui()
        self.start_mode_var.trace_add("write", lambda *_: self._update_schedule_ui())
        self._update_schedule_ui()

    def _build_wiro_tab(self, tab):
        key, secret = load_keys(RUNTIME_DIR)
        self.wiro_key_var = tk.StringVar(value=key)
        self.wiro_secret_var = tk.StringVar(value=secret)
        self.wiro_model_var = tk.StringVar(value=Profile().wiro_model)
        self.wiro_parallel_var = tk.IntVar(value=1)
        self.wiro_timeout_var = tk.IntVar(value=10)
        self.wiro_budget_var = tk.StringVar(value="0")
        self.wiro_show_var = tk.BooleanVar(value=False)
        self._wiro_params: dict = {}
        self._wiro_param_widgets = []

        line1 = ttk.Frame(tab)
        line1.pack(fill="x")
        ttk.Label(line1, text="API key：").pack(side="left")
        self.ent_wiro_key = ttk.Entry(line1, textvariable=self.wiro_key_var, show="•", width=34, font=FS)
        self.ent_wiro_key.pack(side="left")
        ttk.Label(line1, text="　API secret（project 設簽章驗證才填）：").pack(side="left")
        self.ent_wiro_secret = ttk.Entry(line1, textvariable=self.wiro_secret_var, show="•", width=18, font=FS)
        self.ent_wiro_secret.pack(side="left")
        show = ttk.Checkbutton(line1, text="顯示", variable=self.wiro_show_var, command=self._toggle_wiro_show)
        show.pack(side="left", padx=(6, 0))
        ttk.Label(line1, text="（只存本機 runtime，不進設定檔）", foreground=STATUS_COLORS["neutral"]).pack(
            side="left", padx=(6, 0))
        for var in (self.wiro_key_var, self.wiro_secret_var):
            var.trace_add("write", lambda *_: self._save_wiro_keys())

        line2 = ttk.Frame(tab)
        line2.pack(fill="x", pady=(4, 0))
        ttk.Label(line2, text="模型：").pack(side="left")
        self.cmb_wiro_model = ttk.Combobox(line2, textvariable=self.wiro_model_var, values=list(MODELS),
                                           width=36, font=FS)
        self.cmb_wiro_model.pack(side="left")
        self.wiro_param_frame = ttk.Frame(line2)
        self.wiro_param_frame.pack(side="left", padx=(8, 0))
        self.wiro_model_var.trace_add("write", lambda *_: self._render_wiro_params())

        line3 = ttk.Frame(tab)
        line3.pack(fill="x", pady=(4, 0))
        widgets = []
        for text, var in (("同時跑", self.wiro_parallel_var), ("單張逾時(分)", self.wiro_timeout_var)):
            ttk.Label(line3, text=text).pack(side="left", padx=(6, 2))
            sp = ttk.Spinbox(line3, from_=1, to=10 ** 6, textvariable=var, width=5, font=F)
            sp.pack(side="left")
            widgets.append(sp)
        ttk.Label(line3, text="本輪花費上限 USD（0＝不限）").pack(side="left", padx=(12, 2))
        budget = ttk.Entry(line3, textvariable=self.wiro_budget_var, width=8, font=F)
        budget.pack(side="left")
        widgets.append(budget)

        line4 = ttk.Frame(tab)
        line4.pack(fill="x", pady=(4, 0))
        ttk.Label(line4, text="餘額：").pack(side="left", padx=(6, 0))
        self.lbl_wiro_balance = ttk.Label(line4, text="—")
        self.lbl_wiro_balance.pack(side="left")
        self.btn_wiro_balance = ttk.Button(line4, text="查詢餘額", command=self._query_wiro_balance)
        self.btn_wiro_balance.pack(side="left", padx=(6, 0))
        self.lbl_wiro_spent = ttk.Label(line4, text="本輪已花：$0.0000")
        self.lbl_wiro_spent.pack(side="left", padx=(16, 0))
        ttk.Label(line4, text="　失敗不收費、不重試；Wiro 依餘額限制同時張數（餘額 10 美元＝1 張）",
                  foreground=STATUS_COLORS["neutral"]).pack(side="left")

        fixed = [self.ent_wiro_key, self.ent_wiro_secret, show, self.cmb_wiro_model]
        self._lockable += fixed + widgets
        self._profile_widgets += fixed  # 跑的期間（含暫停）不能換金鑰或模型
        self._render_wiro_params()

    def _toggle_wiro_show(self):
        ch = "" if self.wiro_show_var.get() else "•"
        self.ent_wiro_key.configure(show=ch)
        self.ent_wiro_secret.configure(show=ch)

    def _save_wiro_keys(self):
        try:
            save_keys(RUNTIME_DIR, self.wiro_key_var.get(), self.wiro_secret_var.get())
        except OSError as e:
            _write_log(f"wiro key save failed -> {type(e).__name__}", "WARN")

    @staticmethod
    def _param_label(value):
        return "(auto)" if value == "" else value

    def _render_wiro_params(self):
        for w in self._wiro_param_widgets:
            for lst in (self._lockable, self._profile_widgets):
                if w in lst:
                    lst.remove(w)
            w.destroy()
        self._wiro_param_widgets = []
        model = self.wiro_model_var.get().strip().strip("/")
        spec = MODELS.get(model)
        if spec is None:
            w = ttk.Label(self.wiro_param_frame, text="自訂模型：只送 prompt 和參考圖，其他參數用模型預設",
                          foreground=STATUS_COLORS["neutral"])
            w.pack(side="left")
            self._wiro_param_widgets.append(w)
        else:
            current = model_params(model, self._wiro_params.get(model))
            for name, options in spec["select"]:
                labels = [self._param_label(o) for o in options]
                lbl = ttk.Label(self.wiro_param_frame, text=f"{name}：")
                lbl.pack(side="left", padx=(6, 0))
                var = tk.StringVar(value=self._param_label(current[name]))
                cmb = ttk.Combobox(self.wiro_param_frame, textvariable=var, state="readonly", font=FS,
                                   values=labels, width=max(len(x) for x in labels) + 2)
                cmb.pack(side="left")
                cmb.bind("<<ComboboxSelected>>", lambda e, n=name, v=var, opts=options, labs=labels:
                         self._set_wiro_param(model, n, opts[labs.index(v.get())]))
                self._wiro_param_widgets += [lbl, cmb]
                self._lockable.append(cmb)
                self._profile_widgets.append(cmb)
            if self.runner is not None:
                for w in self._wiro_param_widgets:
                    if isinstance(w, ttk.Combobox):
                        w.configure(state="disabled")
        self._schedule_save()

    def _set_wiro_param(self, model, name, value):
        self._wiro_params.setdefault(model, {})[name] = value
        self._schedule_save()

    def _query_wiro_balance(self):
        key, secret = self.wiro_key_var.get().strip(), self.wiro_secret_var.get().strip()
        if not key:
            self.lbl_wiro_balance.config(text="請先填 API key")
            return
        self.lbl_wiro_balance.config(text="查詢中…")

        def work():  # 網路查詢放背景，結果丟回 GUI queue
            try:
                self.events.put(("balance", WiroClient(key, api_secret=secret).balance(), None))
            except WiroError as e:
                self.events.put(("balance", None, e.code))
        threading.Thread(target=work, daemon=True).start()

    def _show_balance(self, value, code):
        if code == "AUTH":
            text = "API key 無效"
        elif code:
            text = f"查不到（{code}）"
        elif value is None:
            text = "查不到（Wiro 沒公開餘額格式，請到 Wiro 後台看）"
        else:
            text = f"${value:.2f}"
        self.lbl_wiro_balance.config(text=text)

    def _engine(self) -> str:
        try:
            return ENGINES[self.nb.index(self.nb.select())]
        except (tk.TclError, IndexError):
            return "web"

    def _lock_tabs(self, lock):
        """執行中（含暫停、等連線、預約）不能切到另一種生圖方式。"""
        current = self.nb.select()
        for tab in self.nb.tabs():
            self.nb.tab(tab, state="disabled" if lock and tab != current else "normal")

    @staticmethod
    def _format_max_jobs(n: int) -> str:
        return "不限" if n <= 0 else f"最多 {n} 張"

    def _parse_max_jobs_input(self) -> int | None:
        try:
            raw = str(self.root.getvar(str(self.max_jobs_var))).strip()
        except tk.TclError:
            return None
        if not raw:
            return None
        try:
            val = int(raw)
        except ValueError:
            return None
        return val if val >= 0 else None

    def _refresh_max_jobs_status(self):
        val = self._parse_max_jobs_input()
        applied_text = self._format_max_jobs(self._applied_max_jobs)
        if val is not None and val == self._applied_max_jobs:
            self.lbl_max_jobs_status.configure(text=f"已套用：{applied_text}", foreground=STATUS_COLORS["ok"])
        else:
            self.lbl_max_jobs_status.configure(text=f"未套用（目前：{applied_text}）", foreground=STATUS_COLORS["error"])

    def _apply_max_jobs(self, _event=None) -> int:
        val = self._parse_max_jobs_input()
        if val is None:
            val = 0
        self._applied_max_jobs = val
        if str(self.root.getvar(str(self.max_jobs_var))).strip() != str(val):
            self.max_jobs_var.set(val)
        self._refresh_max_jobs_status()
        return self._applied_max_jobs

    def _max_jobs(self) -> int:
        return self._apply_max_jobs()

    def _update_mode_ui(self):
        wiro = self._engine() == "wiro"
        mode = self.mode_var.get()
        hints = {MODE_LABELS["gpt"]: "使用 ChatGPT 生圖。",
                 MODE_LABELS["grok"]: "使用 Grok 聊天頁生圖（需 Chrome 已登入 grok.com）。",
                 MODE_LABELS["gemini"]: "使用 Gemini 生圖（需 Chrome 已登入；取原尺寸圖，約多等 10 秒）。"}
        self.lbl_mode_hint.configure(text=hints.get(mode, hints[MODE_LABELS["gpt"]]),
                                     foreground=STATUS_COLORS["neutral"])
        if self.runner is None and self._connect_deadline is None and self._scheduled_at is None:
            self.btn_start.configure(state="normal")
        # 連線燈只跟網頁生圖有關
        if wiro:
            self.lbl_conn.pack_forget()
        elif not self.lbl_conn.winfo_ismapped():
            self.lbl_conn.pack(side="right")

    def _update_schedule_ui(self):
        self.delay_frame.pack_forget()
        self.clock_frame.pack_forget()
        mode = self.start_mode_var.get()
        if mode == START_LABELS["delay"]:
            self.delay_frame.pack(side="left")
        elif mode == START_LABELS["clock"]:
            self.clock_frame.pack(side="left")
        self.btn_start.configure(text="▶ 開始" if mode == START_LABELS["now"] else "預約開始")

    def _show_format_help(self):
        existing = getattr(self, "_format_help_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_set()
            return
        try:
            readme = (Path(PROJECT_ROOT) / "README.md").read_text(encoding="utf-8-sig")
            heading = "## 生圖需求 MD 格式"
            content = readme.split(heading, 1)[1].split("\n## ", 1)[0].strip()
        except (OSError, UnicodeError, IndexError):
            messagebox.showerror("無法開啟說明", "找不到需求格式說明，請確認程式資料夾內的 README.md 完整。", parent=self.root)
            return
        window = tk.Toplevel(self.root)
        self._format_help_window = window
        window.title("生圖需求 MD 格式說明")
        window.transient(self.root)
        width = min(900, self.root.winfo_screenwidth() - 60)
        height = min(720, self.root.winfo_screenheight() - 100)
        window.geometry(f"{width}x{height}")
        window.columnconfigure(0, weight=1)
        window.rowconfigure(1, weight=1)
        ttk.Label(window, text="需求檔格式與範本（可選取文字後按 Ctrl+C 複製）", font=FB).grid(
            row=0, column=0, sticky="w", padx=12, pady=10)
        text = scrolledtext.ScrolledText(window, wrap="word", font=FS, padx=12, pady=8)
        text.grid(row=1, column=0, sticky="nsew", padx=12)
        text.insert("1.0", content)
        text.configure(state="disabled")
        ttk.Button(window, text="關閉", command=window.destroy).grid(row=2, column=0, pady=10)
        window.bind("<Escape>", lambda event: window.destroy())
        text.focus_set()

    def _show_settings_dialog(self, initial_tab: str = "prefix"):
        existing = getattr(self, "_settings_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_set()
            return
        window = tk.Toplevel(self.root)
        self._settings_window = window
        self._r18_settings_window = window
        window.title("設定")
        window.transient(self.root)

        # --- 底部按鈕列與分隔線（先以 side='bottom' pack，確保任何高度下按鈕永遠可見且不被擠壓）---
        btn_bar = ttk.Frame(window, padding=(12, 8, 12, 12))
        btn_bar.pack(side="bottom", fill="x")
        sep = ttk.Separator(window, orient="horizontal")
        sep.pack(side="bottom", fill="x", padx=12, pady=(0, 6))

        nb = ttk.Notebook(window, style="Settings.TNotebook")
        nb.pack(side="top", fill="both", expand=True, padx=12, pady=(12, 6))

        # --- Tab 1: 模型前綴 Prompt ---
        tab_prefix = ttk.Frame(nb, padding=12)
        nb.add(tab_prefix, text=" 模型前綴 Prompt ")

        prefix_nb = ttk.Notebook(tab_prefix, style="SubSettings.TNotebook")
        prefix_nb.pack(fill="both", expand=True)

        prefix_texts = {}
        models = [
            ("gpt", "GPT mode", "ChatGPT (GPT mode) 生圖前綴 Prompt：", self.prompt_prefix_gpt_var.get()),
            ("grok", "Grok mode", "Grok (Grok mode) 生圖前綴 Prompt：", self.prompt_prefix_grok_var.get()),
            ("gemini", "Gemini mode", "Gemini (Gemini mode) 生圖前綴 Prompt：", self.prompt_prefix_gemini_var.get()),
        ]

        presets = [
            "(選擇範本...)",
            "請直接生成圖片，不要提問。",
            "請根據描述生成一張高品質、細節豐富的圖片，不要提問。",
            "High quality photo, 8k resolution, highly detailed, photorealistic",
            "Anime style, vivid colors, detailed lineart, masterpiece",
            "【清空內容】",
        ]

        for prov, label, desc, initial_val in models:
            sub = ttk.Frame(prefix_nb, padding=10)
            prefix_nb.add(sub, text=f" {label} ")

            top_row = ttk.Frame(sub)
            top_row.pack(fill="x", pady=(0, 6))
            ttk.Label(top_row, text=desc, font=FS).pack(side="left")

            preset_cb = ttk.Combobox(top_row, state="readonly", values=presets, width=22, font=FS)
            preset_cb.set(presets[0])
            preset_cb.pack(side="right")

            txt = scrolledtext.ScrolledText(sub, wrap="word", font=FS, height=14, width=60,
                                            relief="solid", bd=1, highlightthickness=1,
                                            highlightbackground="#94A3B8", highlightcolor="#1A6BAF")
            txt.pack(fill="both", expand=True, pady=(0, 6))
            txt.insert("1.0", initial_val)
            prefix_texts[prov] = txt

            def _make_select_handler(target_txt, cb):
                def _on_select(event):
                    choice = cb.get()
                    if choice == "【清空內容】":
                        target_txt.delete("1.0", "end")
                    elif choice and choice != presets[0]:
                        cur = target_txt.get("1.0", "end").strip()
                        if cur:
                            target_txt.insert("end", f"\n{choice}")
                        else:
                            target_txt.insert("1.0", choice)
                    cb.set(presets[0])
                return _on_select

            preset_cb.bind("<<ComboboxSelected>>", _make_select_handler(txt, preset_cb))
            ttk.Label(sub, text="說明：送出該模式任務時，會自動加在 MD 原始 Prompt 前方（留空則不添加）。",
                      foreground="#888888", font=FS).pack(anchor="w")

        cur_provider = next((k for k, v in MODE_LABELS.items() if v == self.mode_var.get()), "gpt")
        prov_order = ["gpt", "grok", "gemini"]
        if cur_provider in prov_order:
            prefix_nb.select(prov_order.index(cur_provider))

        # --- Tab 2: 違規被拒重試 ---
        tab_r18 = ttk.Frame(nb, padding=12)
        nb.add(tab_r18, text=" 違規被拒重試 ")

        limit_var = tk.IntVar(value=self.r18_retry_limit_var.get())
        text_var = tk.StringVar(value=self.r18_retry_text_var.get())

        row1 = ttk.Frame(tab_r18)
        row1.pack(fill="x", pady=(0, 10))
        ttk.Label(row1, text="重試次數：", font=FS).pack(side="left")
        sp_limit = ttk.Spinbox(row1, from_=0, to=10, textvariable=limit_var, width=5, font=F)
        sp_limit.pack(side="left", padx=(4, 8))
        ttk.Label(row1, text="次（設 0 代表被拒直接記錄失敗、不重試）", foreground="#666666", font=FS).pack(side="left")

        row2 = ttk.Frame(tab_r18)
        row2.pack(fill="x", pady=(0, 10))
        ttk.Label(row2, text="重試送出文字：", font=FS).pack(side="left")
        ent_text = ttk.Entry(row2, textvariable=text_var, font=FS, width=42)
        ent_text.pack(side="left", fill="x", expand=True, padx=(4, 0))

        row3 = ttk.Frame(tab_r18)
        row3.pack(fill="x", pady=(0, 4))
        ttk.Label(row3, text="觸發判定關鍵字：", font=FS).pack(side="left")
        ttk.Label(row3, text="（被 ChatGPT 拒絕且回覆命中任一詞時觸發）", foreground="#666666", font=FS).pack(side="left")

        txt_keywords = scrolledtext.ScrolledText(tab_r18, wrap="word", font=FS, height=8, width=60,
                                                 relief="solid", bd=1, highlightthickness=1,
                                                 highlightbackground="#94A3B8", highlightcolor="#1A6BAF")
        txt_keywords.pack(fill="both", expand=True, pady=(0, 4))
        txt_keywords.insert("1.0", self.r18_keywords_var.get())

        row4 = ttk.Frame(tab_r18)
        row4.pack(fill="x", pady=(0, 6))
        ttk.Label(row4, text="說明：多個關鍵字以逗號 (,) 或換行隔開。", foreground="#888888", font=FS).pack(side="left")

        tab_quota = ttk.Frame(nb, padding=12)
        nb.add(tab_quota, text=" 額度不足 ")
        ttk.Label(tab_quota, text="額度不足關鍵字（命中任一詞時停止送出並等待）：", font=FS).pack(anchor="w")
        txt_quota = scrolledtext.ScrolledText(tab_quota, name="limit_keywords", wrap="word", font=FS, height=8, width=60)
        txt_quota.pack(fill="both", expand=True, pady=(8, 4))
        txt_quota.insert("1.0", self.limit_keywords_var.get())
        ttk.Label(tab_quota, text="多個關鍵字以逗號或換行隔開；與拒絕同時命中時優先等待額度。\n"
                  "內建額度判斷仍會生效；無法辨識恢復時間時，使用主畫面的上限等待時間。",
                  font=FS, justify="left").pack(anchor="w")

        tab_failures = ttk.Frame(nb, padding=12)
        nb.add(tab_failures, text=" 失敗次數 ")
        failure_var = tk.IntVar(value=self.failure_limit_var.get())
        failure_row = ttk.Frame(tab_failures)
        failure_row.pack(fill="x", pady=(0, 12))
        ttk.Label(failure_row, text="累計失敗達", font=FS).pack(side="left")
        ttk.Spinbox(failure_row, name="failure_limit", from_=0, to=999999,
                    textvariable=failure_var, width=7, font=F).pack(side="left", padx=8)
        ttk.Label(failure_row, text="次就跳過（0＝不限）", font=FS).pack(side="left")
        ttk.Label(tab_failures, text="網頁生圖與 Wiro API 共用，隨專案設定檔儲存。\n"
                  "每張圖最終失敗後，MD 的「失敗次數」加 1；同次任務內重試不重複計次。\n"
                  "成功後保留歷史次數。需要重新累計時，將 MD 的次數改成 0。",
                  font=FS, justify="left", wraplength=650).pack(anchor="w")

        breaker_min_var = tk.IntVar(value=self.breaker_min_var.get())
        breaker_rounds_var = tk.IntVar(value=self.breaker_rounds_var.get())
        ttk.Separator(tab_failures).pack(fill="x", pady=14)
        ttk.Label(tab_failures, text="連續 3 張失敗（被拒或沒出圖，原因不明）時自動休息再重送", font=FS).pack(anchor="w")
        brk1 = ttk.Frame(tab_failures)
        brk1.pack(fill="x", pady=(8, 6))
        ttk.Label(brk1, text="每次休息", font=FS).pack(side="left")
        ttk.Spinbox(brk1, name="breaker_cooldown_min", from_=1, to=999999,
                    textvariable=breaker_min_var, width=7, font=F).pack(side="left", padx=8)
        ttk.Label(brk1, text="分鐘後重送那 3 張", font=FS).pack(side="left")
        brk2 = ttk.Frame(tab_failures)
        brk2.pack(fill="x", pady=(0, 6))
        ttk.Label(brk2, text="連續", font=FS).pack(side="left")
        ttk.Spinbox(brk2, name="breaker_cooldown_rounds", from_=1, to=999999,
                    textvariable=breaker_rounds_var, width=7, font=F).pack(side="left", padx=8)
        ttk.Label(brk2, text="輪休息後仍失敗，才完全停止等你處理", font=FS).pack(anchor="w", side="left")
        ttk.Label(tab_failures, text="成功任何一張，或按「繼續」，輪數就重新計算。執行中的任務沿用開始時的設定。",
                  font=FS, foreground="#666666", justify="left", wraplength=650).pack(anchor="w")

        tab_followup = ttk.Frame(nb, padding=12)
        nb.add(tab_followup, text=" 沒出圖時補送 ")
        followup_var = tk.StringVar(value=self.followup_var.get())
        ttk.Label(tab_followup, text="只回文字、沒有圖片時送出的文字：", font=FS).pack(anchor="w")
        ttk.Entry(tab_followup, name="followup_text", textvariable=followup_var,
                  font=FS).pack(fill="x", pady=(8, 12))
        ttk.Label(tab_followup, text="每張最多補送 1 次。違規被拒時的文字請到「違規被拒重試」分開設定。\n"
                  "執行中的任務沿用開始時的設定，修改後請停止再重新開始。",
                  font=FS, justify="left", wraplength=650).pack(anchor="w")

        if initial_tab == "r18":
            nb.select(1)
        elif initial_tab == "failures":
            nb.select(3)

        def _reset_defaults():
            followup_var.set(Profile().followup_text)
            failure_var.set(Profile().failure_limit)
            breaker_min_var.set(Profile().breaker_cooldown_min)
            breaker_rounds_var.set(Profile().breaker_cooldown_rounds)
            limit_var.set(Profile().r18_retry_limit)
            text_var.set(Profile().r18_retry_text)
            txt_keywords.delete("1.0", "end")
            txt_keywords.insert("1.0", Profile().r18_keywords)
            txt_quota.delete("1.0", "end")
            txt_quota.insert("1.0", Profile().limit_keywords)
            for prov, t in prefix_texts.items():
                t.delete("1.0", "end")
                t.insert("1.0", getattr(Profile(), f"prompt_prefix_{prov}", ""))

        def _save_and_close():
            try:
                failure_limit = int(failure_var.get())
                if failure_limit < 0:
                    raise ValueError
            except (tk.TclError, ValueError):
                messagebox.showerror("設定錯誤", "失敗門檻須為 0 或正整數。", parent=window)
                nb.select(3)
                return
            try:
                b_min, b_rounds = int(breaker_min_var.get()), int(breaker_rounds_var.get())
                if b_min < 1 or b_rounds < 1:
                    raise ValueError
            except (tk.TclError, ValueError):
                messagebox.showerror("設定錯誤", "休息分鐘數與輪數須為正整數。", parent=window)
                nb.select(3)
                return
            self.failure_limit_var.set(failure_limit)
            self.breaker_min_var.set(b_min)
            self.breaker_rounds_var.set(b_rounds)
            self.followup_var.set(followup_var.get().strip() or Profile().followup_text)
            try:
                val = int(limit_var.get())
            except (tk.TclError, ValueError):
                val = Profile().r18_retry_limit
            self.r18_retry_limit_var.set(max(0, val))
            new_text = text_var.get().strip()
            self.r18_retry_text_var.set(new_text or Profile().r18_retry_text)
            raw_kw = txt_keywords.get("1.0", "end").strip()
            self.r18_keywords_var.set(raw_kw or Profile().r18_keywords)
            self.limit_keywords_var.set(txt_quota.get("1.0", "end").strip() or Profile().limit_keywords)
            self.prompt_prefix_gpt_var.set(prefix_texts["gpt"].get("1.0", "end").strip())
            self.prompt_prefix_grok_var.set(prefix_texts["grok"].get("1.0", "end").strip())
            self.prompt_prefix_gemini_var.set(prefix_texts["gemini"].get("1.0", "end").strip())
            self._flush_save()  # 立即寫入設定檔，不延遲
            self._scan()
            self._set_status("設定已儲存至專案設定檔。")
            _write_log("settings saved to profile")
            window.destroy()

        def _has_changes():
            if followup_var.get().strip() != self.followup_var.get().strip():
                return True
            try:
                if int(failure_var.get()) != self.failure_limit_var.get():
                    return True
                if int(breaker_min_var.get()) != self.breaker_min_var.get():
                    return True
                if int(breaker_rounds_var.get()) != self.breaker_rounds_var.get():
                    return True
            except (tk.TclError, ValueError):
                return True
            try:
                if int(limit_var.get()) != self.r18_retry_limit_var.get():
                    return True
            except (tk.TclError, ValueError):
                pass
            if text_var.get().strip() != self.r18_retry_text_var.get().strip():
                return True
            if txt_keywords.get("1.0", "end").strip() != self.r18_keywords_var.get().strip():
                return True
            if txt_quota.get("1.0", "end").strip() != self.limit_keywords_var.get().strip():
                return True
            if prefix_texts["gpt"].get("1.0", "end").strip() != self.prompt_prefix_gpt_var.get().strip():
                return True
            if prefix_texts["grok"].get("1.0", "end").strip() != self.prompt_prefix_grok_var.get().strip():
                return True
            if prefix_texts["gemini"].get("1.0", "end").strip() != self.prompt_prefix_gemini_var.get().strip():
                return True
            return False

        def _on_cancel():
            if _has_changes():
                ans = messagebox.askyesnocancel("尚未儲存", "設定內容已修改，是否要儲存變更？", parent=window)
                if ans is True:
                    _save_and_close()
                elif ans is False:
                    window.destroy()
            else:
                window.destroy()

        ttk.Button(btn_bar, text="恢復預設值", command=_reset_defaults).pack(side="left")
        ttk.Button(btn_bar, text="取消", command=_on_cancel).pack(side="right", padx=(8, 0))
        btn_save = ttk.Button(btn_bar, text="儲存設定", command=_save_and_close)
        btn_save.pack(side="right")

        window.protocol("WM_DELETE_WINDOW", _on_cancel)
        window.bind("<Escape>", lambda event: _on_cancel())
        window.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        win_w = min(1400, max(1000, sw - 60))
        win_h = min(900, max(700, sh - 90))
        rx, ry = self.root.winfo_x(), self.root.winfo_y()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        x = max(10, rx + (rw - win_w) // 2)
        y = max(10, ry + (rh - win_h) // 2)
        window.geometry(f"{win_w}x{win_h}+{x}+{y}")
        window.minsize(min(760, sw - 60), min(540, sh - 90))
        window.resizable(True, True)
        window.grab_set()
        window.focus_set()

    def _show_r18_settings(self):
        self._show_settings_dialog(initial_tab="r18")

    def _all_vars(self):
        out = [self.mode_var, self.order_var, self.shared_ref_var, self.tabs_var, self.delay_min_var, self.delay_max_var,
               self.limit_wait_var, self.timeout_var, self.followup_var,
               self.prompt_prefix_gpt_var, self.prompt_prefix_grok_var, self.prompt_prefix_gemini_var,
               self.r18_retry_limit_var, self.r18_retry_text_var, self.r18_keywords_var, self.limit_keywords_var, self.failure_limit_var,
               self.breaker_min_var, self.breaker_rounds_var,
               self.wiro_parallel_var, self.wiro_timeout_var, self.wiro_budget_var]
        for v in self.rows:
            out += list(v.values())
        return out

    # ---- 設定檔 ----

    def _load_initial_profile(self):
        names = list_profiles(PROFILES_DIR)
        name = get_last(PROFILES_DIR) or (names[0] if names else None)
        if name is None:
            save_profile(PROFILES_DIR, DEFAULT_PROFILE, Profile())
            name = DEFAULT_PROFILE
        self._switch_profile(name)

    def _refresh_profile_list(self):
        self.cmb_profile["values"] = list_profiles(PROFILES_DIR)
        self.profile_var.set(self.profile_name or "")

    def _switch_profile(self, name):
        self._flush_save()
        self.profile_name = name
        set_last(PROFILES_DIR, name)
        self._profile_to_ui(load_profile(PROFILES_DIR, name))
        self._refresh_profile_list()

    def _profile_to_ui(self, p: Profile):
        self._loading = True
        try:
            self.mode_var.set(MODE_LABELS.get(p.provider, MODE_LABELS["gpt"]))
            self.order_var.set("隨機" if p.random_order else "依序")
            self.prompt_prefix_gpt_var.set(p.prompt_prefix_gpt)
            self.prompt_prefix_grok_var.set(p.prompt_prefix_grok)
            self.prompt_prefix_gemini_var.set(p.prompt_prefix_gemini)
            self.shared_ref_var.set(p.shared_ref_dir)
            self.tabs_var.set(p.tabs)
            self.delay_min_var.set(p.delay_min)
            self.delay_max_var.set(p.delay_max)
            self.limit_wait_var.set(p.limit_wait_min)
            self.timeout_var.set(p.job_timeout_min)
            self.followup_var.set(p.followup_text)
            self.r18_retry_limit_var.set(p.r18_retry_limit)
            self.failure_limit_var.set(p.failure_limit)
            self.breaker_min_var.set(p.breaker_cooldown_min)
            self.breaker_rounds_var.set(p.breaker_cooldown_rounds)
            self.r18_retry_text_var.set(p.r18_retry_text)
            self.r18_keywords_var.set(p.r18_keywords)
            self.limit_keywords_var.set(p.limit_keywords)
            self._wiro_params = {k: dict(v) for k, v in p.wiro_params.items() if isinstance(v, dict)}
            self.wiro_model_var.set(p.wiro_model)
            self._render_wiro_params()  # 換設定檔時模型可能沒變，參數選項仍要重畫
            self.wiro_parallel_var.set(p.wiro_parallel)
            self.wiro_timeout_var.set(p.wiro_timeout_min)
            self.wiro_budget_var.set(f"{p.wiro_budget:g}")
            self.nb.select(ENGINES.index(p.engine))
            for v, row in zip(self.rows, p.rows):
                v["enabled"].set(row.enabled)
                v["md_path"].set(row.md_path)
                v["out_dir"].set(row.out_dir)
                v["ref_dir"].set(row.ref_dir)
            self._scroll_all_path_entries()
        finally:
            self._loading = False

    def _ui_to_profile(self) -> Profile:
        def num(var, default):
            try:
                return int(var.get())
            except (tk.TclError, ValueError):
                return default
        p = Profile(
            random_order=self.order_var.get() == "隨機",
            provider=next((key for key, label in MODE_LABELS.items() if label == self.mode_var.get()), "gpt"),
            prompt_prefix_gpt=self.prompt_prefix_gpt_var.get().strip(),
            prompt_prefix_grok=self.prompt_prefix_grok_var.get().strip(),
            prompt_prefix_gemini=self.prompt_prefix_gemini_var.get().strip(),
            shared_ref_dir=self.shared_ref_var.get().strip(),
            tabs=num(self.tabs_var, 2), delay_min=num(self.delay_min_var, 30), delay_max=num(self.delay_max_var, 90),
            limit_wait_min=num(self.limit_wait_var, 60), job_timeout_min=num(self.timeout_var, 10),
            followup_text=self.followup_var.get().strip() or Profile().followup_text,
            r18_retry_limit=num(self.r18_retry_limit_var, 3),
            failure_limit=num(self.failure_limit_var, 3),
            breaker_cooldown_min=num(self.breaker_min_var, 10),
            breaker_cooldown_rounds=num(self.breaker_rounds_var, 1),
            r18_retry_text=self.r18_retry_text_var.get().strip() or Profile().r18_retry_text,
            r18_keywords=self.r18_keywords_var.get().strip() or Profile().r18_keywords,
            limit_keywords=self.limit_keywords_var.get().strip() or Profile().limit_keywords,
            engine=self._engine(), wiro_model=self.wiro_model_var.get(),
            wiro_params={k: dict(v) for k, v in self._wiro_params.items()},
            wiro_parallel=num(self.wiro_parallel_var, 1), wiro_timeout_min=num(self.wiro_timeout_var, 10))
        try:
            p.wiro_budget = float(self.wiro_budget_var.get() or 0)
        except ValueError:
            p.wiro_budget = 0.0
        p.rows = [QueueRow(enabled=v["enabled"].get(), md_path=v["md_path"].get().strip(),
                           out_dir=v["out_dir"].get().strip(), ref_dir=v["ref_dir"].get().strip())
                  for v in self.rows]
        return normalize(p)  # 手打 0 或負數時，跟讀設定檔用同一套檢查

    def _schedule_save(self):
        if self._loading or not self.profile_name:
            return
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(600, self._flush_save)

    def _flush_save(self):
        if self._save_job:
            self.root.after_cancel(self._save_job)
            self._save_job = None
        if self.profile_name and not self._loading:
            try:
                save_profile(PROFILES_DIR, self.profile_name, self._ui_to_profile())
            except OSError as e:
                _write_log(f"save profile -> {type(e).__name__}", "ERROR")

    def _save_as(self):
        name = simpledialog.askstring("另存新設定檔", "設定檔名稱：", parent=self.root)
        if not name:
            return
        name = name.strip()
        try:
            save_profile(PROFILES_DIR, name, self._ui_to_profile())
        except ValueError:
            messagebox.showerror("名稱不能用", '名稱不能包含 \\ / : * ? " < > |，也不能以底線開頭。')
            return
        self.profile_name = name
        set_last(PROFILES_DIR, name)
        self._refresh_profile_list()

    def _delete_profile(self):
        names = list_profiles(PROFILES_DIR)
        if len(names) <= 1:
            messagebox.showinfo("無法刪除", "至少要保留一個設定檔。")
            return
        if not messagebox.askyesno("刪除設定檔", f"確定刪除「{self.profile_name}」？"):
            return
        delete_profile(PROFILES_DIR, self.profile_name)
        self.profile_name = None
        self._switch_profile(list_profiles(PROFILES_DIR)[0])

    # ---- 佇列列操作 ----

    def _sync_image_status(self):
        if self.runner is not None or self._scheduled_at is not None or self._connect_deadline is not None:
            return
        index = self.sync_row_var.get()
        if not 0 <= index < len(self.rows):
            messagebox.showinfo("同步圖片狀態", "請先選擇佇列右側的一列。", parent=self.root)
            return
        row = self._row_values(index)
        md_raw, out_raw = clean_path(row["md_path"]), clean_path(row["out_dir"])
        if not md_raw or not out_raw:
            messagebox.showerror("同步圖片狀態", "請填寫該列的 MD 檔和輸出資料夾。", parent=self.root)
            return
        md, out = Path(md_raw).resolve(), Path(out_raw).resolve()
        if not messagebox.askyesno("確認同步路徑", f"MD 檔：\n{md}\n\n輸出資料夾：\n{out}\n\n確認後開始比對？", parent=self.root, default="no"):
            return
        try:
            plan = plan_image_sync(md, out)
            if not plan.total:
                messagebox.showinfo("同步圖片狀態", "沒有可同步的有效需求。", parent=self.root)
                return
            count = plan.to_true + plan.to_false
            summary = (f"有效需求：{plan.total} 筆\n改為 true：{plan.to_true} 筆\n"
                       f"改為 false：{plan.to_false} 筆\n差異率：{count / plan.total:.1%}")
            if count * 10 >= plan.total * 3 and not messagebox.askyesno(
                    "確認寫回圖片狀態", summary + "\n\n差異達 30%，確定寫回？", parent=self.root, default="no"):
                return
            apply_image_sync(md, plan)
            messagebox.showinfo("同步完成", summary, parent=self.root)
        except (OSError, UnicodeError, SpecError) as exc:
            messagebox.showerror("同步失敗", f"無法同步：{exc}", parent=self.root)

    @staticmethod
    def _scroll_entry_end(entry: ttk.Entry, force: bool = False):
        """讓路徑欄顯示最右邊（檔名／最後一層資料夾），編輯中不搶捲動。"""
        try:
            if not entry.winfo_exists():
                return
            if not force and entry.focus_get() is entry:
                return
            entry.xview_moveto(1.0)
        except (tk.TclError, KeyError):
            pass

    def _bind_path_entry(self, entry: ttk.Entry, var: tk.StringVar):
        self._path_entries.append(entry)
        var.trace_add("write", lambda *_, e=entry: self.root.after_idle(lambda: self._scroll_entry_end(e)))
        entry.bind("<FocusOut>", lambda _ev, e=entry: self._scroll_entry_end(e, force=True), add="+")
        entry.bind("<Configure>", lambda _ev, e=entry: self._scroll_entry_end(e), add="+")

    def _scroll_all_path_entries(self):
        for entry in self._path_entries:
            self.root.after_idle(lambda e=entry: self._scroll_entry_end(e, force=True))

    def _row_values(self, i):
        return {k: var.get() for k, var in self.rows[i].items()}

    def _set_row(self, i, values):
        for k, var in self.rows[i].items():
            var.set(values[k])

    def _move_row(self, i, delta):
        j = i + delta
        if 0 <= j < ROW_COUNT:
            a, b = self._row_values(i), self._row_values(j)
            self._set_row(i, b)
            self._set_row(j, a)
            self._scroll_all_path_entries()

    def _clear_row(self, i):
        self._set_row(i, {"enabled": True, "md_path": "", "out_dir": "", "ref_dir": ""})
        self._scroll_all_path_entries()

    def _pick_md(self, var, entry=None):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("Markdown", "*.md"), ("全部檔案", "*.*")])
        if path:
            var.set(os.path.normpath(path))
            if entry is not None:
                self.root.after_idle(lambda e=entry: self._scroll_entry_end(e, force=True))

    def _pick_dir(self, var, entry=None):
        path = filedialog.askdirectory(parent=self.root)
        if path:
            var.set(os.path.normpath(path))
            if entry is not None:
                self.root.after_idle(lambda e=entry: self._scroll_entry_end(e, force=True))

    # ---- 掃描與狀態清單 ----

    def _scan(self):
        self._scan_jobs(self._ui_to_profile())

    def _scan_jobs(self, p):
        """掃描並顯示；回傳套用勾選後的段落。"""
        jobs, errors = build_jobs(p.rows, p.shared_ref_dir, p.failure_limit,
                                  p.provider if p.engine == "web" else "gpt")
        self._show_jobs(jobs, errors)
        return self._jobs

    def _show_jobs(self, jobs, errors):
        # runner 傳來的清單可能是暫停前的勾選，一律以畫面上的勾選為準
        jobs = apply_selection(jobs, self._excluded)
        self._jobs, self._errors = jobs, errors
        top = self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        counts = {}
        for no, j in enumerate(jobs, 1):
            counts[j.status] = counts.get(j.status, 0) + 1
            self.tree.insert("", "end", iid=j.key, values=(
                self._run_mark(j), no, j.md_path.name, j.tag, STATUS_TEXT.get(j.status, j.status),
                reason_text(j.reason)))
        self.tree.yview_moveto(top)
        summary = "　".join(f"{STATUS_TEXT[s]} {counts.get(s, 0)}" for s in ("ready", "running", "done", "skipped", "failed"))
        if errors:
            summary += "　｜　" + "；".join(row_error_text(e) for e in errors)
        self.lbl_summary.config(text=summary, foreground=STATUS_COLORS["error"] if errors else "")

    @staticmethod
    def _run_mark(job):
        if not is_selectable(job):
            return ""
        return "☐" if job.reason == "unchecked" else "☑"

    def _selection_editable(self):
        return self.runner is None or self._paused

    def _on_tree_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell" or self.tree.identify_column(event.x) != "#1":
            return
        key = self.tree.identify_row(event.y)
        job = next((j for j in self._jobs if j.key == key), None)
        if job is None or not is_selectable(job) or not self._selection_editable():
            return
        self._excluded.symmetric_difference_update({key})
        self._show_jobs(self._jobs, self._errors)
        return "break"

    def _select_from(self):
        try:
            n = int(self.start_from_var.get())
        except (tk.TclError, ValueError):
            return
        for no, j in enumerate(self._jobs, 1):
            if is_selectable(j):
                (self._excluded.add if no < n else self._excluded.discard)(j.key)
        self._show_jobs(self._jobs, self._errors)

    def _select_all(self):
        self._excluded.difference_update(j.key for j in self._jobs)
        self._show_jobs(self._jobs, self._errors)

    def _update_job(self, key, status, reason):
        if self.tree.exists(key):
            self.tree.set(key, "run", "" if status in ("running", "done", "failed") else self.tree.set(key, "run"))
            self.tree.set(key, "status", STATUS_TEXT.get(status, status))
            self.tree.set(key, "reason", reason_text(reason))
            if status == "running":
                self.tree.see(key)

    # ---- 執行控制 ----

    def _request_start(self):
        if self.runner is not None or self._scheduled_at is not None or self._connect_deadline is not None:
            return
        mode = next((key for key, label in START_LABELS.items() if label == self.start_mode_var.get()), "")
        try:
            target = resolve_start_time(mode, self.start_delay_var.get(), self.start_clock_var.get(), datetime.now())
        except ValueError as e:
            messagebox.showerror("預約設定有誤", str(e), parent=self.root)
            return
        if target is None:
            self._start()
            return
        p = self._ui_to_profile()
        jobs = self._scan_jobs(p)
        if not any(j.status == "ready" for j in jobs):
            messagebox.showinfo("沒有可跑的圖", "目前沒有可以預約的段落，請看狀態清單的原因。", parent=self.root)
            return
        self._flush_save()
        self._scheduled_at = target
        self._set_running_ui(True)
        self.btn_pause.configure(state="disabled")
        self.btn_stop.configure(state="disabled")
        self.btn_cancel_schedule.configure(state="normal")
        _write_log(f"start scheduled for {target:%Y-%m-%d %H:%M:%S}")
        self._check_schedule()

    def _check_schedule(self):
        if self._schedule_after is not None:
            self.root.after_cancel(self._schedule_after)
            self._schedule_after = None
        if self._scheduled_at is None:
            return
        remaining = math.ceil((self._scheduled_at - datetime.now()).total_seconds())
        if remaining <= 0:
            self._scheduled_at = None
            self._set_running_ui(False)
            _write_log("scheduled start due")
            self._start()  # 直接執行，不能再走預約入口
            return
        hours, rest = divmod(remaining, 3600)
        minutes, seconds = divmod(rest, 60)
        self._set_status(f"預約中：{self._scheduled_at:%m/%d %H:%M:%S} 開始"
                         f"（剩餘 {hours:02d}:{minutes:02d}:{seconds:02d}）；工具與電腦需保持開啟、勿睡眠")
        self._schedule_after = self.root.after(1000, self._check_schedule)

    def _cancel_schedule(self):
        if self._schedule_after is not None:
            self.root.after_cancel(self._schedule_after)
            self._schedule_after = None
        if self._scheduled_at is None:
            return
        self._scheduled_at = None
        self._set_running_ui(False)
        self._set_status("已取消預約")
        _write_log("scheduled start cancelled")

    def _start(self):
        self._flush_save()
        p = self._ui_to_profile()
        if p.engine == "wiro":
            self._start_wiro(p)
            return
        jobs = self._scan_jobs(p)
        if not any(j.status == "ready" for j in jobs):
            messagebox.showinfo("沒有可跑的圖", "目前沒有可以跑的段落，請看狀態清單的原因。")
            return
        if not self.bridge.connected(within_sec=60) and self._connect_deadline is None:
            # 先幫使用者開 Chrome（或等已開的 Chrome 喚醒擴充功能），連上後自動開始
            self._auto_open_chrome()
            self._connect_deadline = datetime.now().timestamp() + CONNECT_WAIT_SEC
            self.status_var.set("等待擴充功能連線，連上後自動開始…")
            self.btn_start.config(state="disabled")
            self.cmb_mode.config(state="disabled")
            self._lock_tabs(True)
            self.root.after(1000, self._wait_connect_then_start)
            return
        self._connect_deadline = None
        if not self.bridge.connected(within_sec=60):
            if not messagebox.askyesno("擴充功能未連線",
                                       "還沒偵測到 Chrome 擴充功能連線。\n請確認 Chrome 開著並已載入擴充功能。\n\n仍要開始嗎？"):
                return
        self.runner = Runner(p, self.bridge, self.events, self.store, excluded=self._excluded,
                             max_jobs=self._max_jobs())
        self._paused = False
        self._set_running_ui(True)
        self.runner.start()

    def _start_wiro(self, p):
        key = self.wiro_key_var.get().strip()
        if not key:
            self._connect_deadline = None
            messagebox.showinfo("還沒填 API key", "請先在「Wiro API」分頁填入 API key。", parent=self.root)
            return
        jobs = self._scan_jobs(p)
        if not any(j.status == "ready" for j in jobs):
            messagebox.showinfo("沒有可跑的圖", "目前沒有可以跑的段落，請看狀態清單的原因。")
            return
        model = p.wiro_model
        client = WiroClient(key, model, model_params(model, p.wiro_params.get(model)),
                            api_secret=self.wiro_secret_var.get())
        self.lbl_wiro_spent.config(text="本輪已花：$0.0000")
        self.runner = WiroRunner(p, client, self.events, self.store, excluded=self._excluded,
                                 max_jobs=self._max_jobs())
        self._paused = False
        self._set_running_ui(True)
        self.runner.start()

    def _wait_connect_then_start(self):
        if self._connect_deadline is None:
            return
        if self.bridge.connected() or datetime.now().timestamp() >= self._connect_deadline:
            self.btn_start.config(state="normal")
            self.cmb_mode.config(state="readonly")
            self._lock_tabs(False)
            self._start()  # 連上就直接跑；逾時則走原本的「仍要開始嗎？」詢問
            return
        self.root.after(1000, self._wait_connect_then_start)

    def _toggle_pause(self):
        if not self.runner:
            return
        if self._paused:
            self._flush_save()
            self.runner.resume(self._ui_to_profile(), self._excluded, self._max_jobs())  # 暫停期間改的設定、勾選一起套用
            self._set_settings_editable(False)
        else:
            self.runner.pause()

    def _stop(self):
        if self.runner:
            self.runner.stop()
            self.btn_stop.config(state="disabled")
            self.btn_pause.config(state="disabled")
            self._set_settings_editable(True)  # 改的值用在下一輪
            # runner 可能正卡在送出（上傳＋貼字最多數十秒），要等它回來才會發 stopping；先自己顯示，不然看起來像當掉
            self._set_status("停止中：等手上正在產的圖跑完（約 1～3 分鐘），不會再送新的圖")

    def _resume_limit(self):
        if self.runner:
            self.runner.resume_limit_now()

    def _set_running_ui(self, running):
        state = "disabled" if running else "normal"
        for w in self._lockable:
            try:
                readonly = w in (self.cmb_profile, self.cmb_mode, self.cmb_start_mode, self.order_combo) or (
                    isinstance(w, ttk.Combobox) and w in self._wiro_param_widgets)
                w.configure(state="readonly" if readonly and not running else state)
            except tk.TclError:
                pass
        self.btn_scan.config(state=state)
        self.btn_sync.config(state=state)
        self.btn_start.config(state=state)
        self.btn_pause.config(state="normal" if running else "disabled", text="暫停")
        self.btn_stop.config(state="normal" if running else "disabled")
        self.btn_resume_limit.config(state="disabled")
        self.btn_cancel_schedule.configure(state="disabled")
        self._lock_tabs(running)
        if not running:
            self._update_mode_ui()

    def _set_settings_editable(self, editable):
        """暫停／停止中開放改設定（節奏、補送文字、佇列）；設定檔切換仍鎖住。"""
        for w in self._lockable:
            if w in self._profile_widgets:
                continue
            try:
                w.configure(state=("readonly" if w is self.order_combo else "normal") if editable else "disabled")
            except tk.TclError:
                pass

    def _set_status(self, text, kind="neutral"):
        self.status_var.set(text)
        self.lbl_status.config(fg=STATUS_COLORS[kind])

    def _on_state(self, code, extra):
        self.btn_resume_limit.config(state="normal" if code == "limit_wait" else "disabled")
        if code == "limit_wait":
            self._set_status(f"已達額度上限，預計 {datetime.fromtimestamp(extra):%m/%d %H:%M} 自動恢復", "error")
        elif code == "needs_user":
            self._paused = True
            self.btn_pause.config(text="繼續")
            self._set_settings_editable(True)
            self._set_status("需要你處理：" + needs_user_text(extra) + "　→ 處理好後按「繼續」", "error")
        elif code == "paused":
            self._paused = True
            self.btn_pause.config(text="繼續")
            self._set_settings_editable(True)
            self._set_status(STATE_TEXT[code])
        elif code == "running":
            self._paused = False
            self.btn_pause.config(text="暫停")
            self._set_settings_editable(False)
            self._set_status(STATE_TEXT[code], "ok")
        elif code == "stopping":
            self._set_settings_editable(True)
            self._set_status(STATE_TEXT[code])
        elif code == "finished":
            self._set_running_ui(False)
            self._set_status(STATE_TEXT[code], "ok")
            self.runner = None

    # ---- queue／連線輪詢 ----

    def _append_log(self, line):
        self.log_text.config(state="normal")
        self.log_text.insert("end", line + "\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def _poll_queue(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "scan":
                    self._show_jobs(event[1], event[2])
                elif kind == "job":
                    self._update_job(*event[1:])
                elif kind == "state":
                    self._on_state(event[1], event[2])
                elif kind == "log":
                    self._append_log(event[1])
                elif kind == "cost":
                    self.lbl_wiro_spent.config(text=f"本輪已花：${event[1]:.4f}")
                elif kind == "balance":
                    self._show_balance(event[1], event[2])
        except queue.Empty:
            pass
        self.root.after(150, self._poll_queue)

    def _poll_connection(self):
        if self.bridge.connected():
            self.lbl_conn.config(text="● 擴充功能已連線", foreground=STATUS_COLORS["ok"])
        else:
            self.lbl_conn.config(text="● 擴充功能未連線（Chrome 要開著並載入擴充功能）", foreground=STATUS_COLORS["error"])
        self.root.after(2000, self._poll_connection)

    # ---- 關閉 ----

    def _on_close(self):
        if self._scheduled_at is not None:
            if not messagebox.askyesno("取消預約並關閉", f"已預約 {self._scheduled_at:%m/%d %H:%M} 開始，關閉工具會取消預約。\n確定關閉嗎？", parent=self.root):
                return
            self._cancel_schedule()
        if self.runner and self.runner.is_alive():
            if not messagebox.askyesno("確認關閉", "還在跑圖，確定要關閉嗎？\n正在產生的圖會中斷，下次開始時會重新產生。"):
                return
            self.runner.stop()
            self.bridge.cancel_all()
            self.runner.join(timeout=5)
        self._flush_save()
        self.store.close()
        self.root.destroy()


def run(bridge):
    root = tk.Tk()
    try:  # 視窗左上角與工作列的 icon（取代預設羽毛）
        root.iconbitmap(default=str(Path(__file__).with_name("app_icon.ico")))
    except tk.TclError:
        pass
    ToolApp(root, bridge)
    # 依螢幕可用大小開視窗：固定 900 高在 1440x900 螢幕上會超出底部，邊框拉不到
    root.update_idletasks()
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    w = min(max(root.winfo_reqwidth(), 1180), sw - 40)
    h = min(max(root.winfo_reqheight(), int(sh * 0.85)), sh - 90)
    root.geometry(f"{w}x{h}+{(sw - w) // 2}+10")
    root.minsize(min(900, w), min(600, h))
    # 地雷八：先置頂讓視窗一定看得到，顯示後取消置頂
    root.attributes("-topmost", True)
    root.update()
    root.attributes("-topmost", False)
    root.mainloop()
