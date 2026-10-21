"""GPT 圖片產生器 — tkinter 主視窗（唯一操作介面）。

業務邏輯在 jobs / runner / profiles；這裡只管畫面與把使用者操作轉給 runner。
"""
import ctypes
import os
import queue
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk

import chrome
from jobs import QueueRow, build_jobs
from logger import PROJECT_ROOT, _write_log
from profiles import (ROW_COUNT, Profile, delete_profile, get_last, list_profiles, load_profile,
                      normalize, save_profile, set_last)
from runner import Runner
from store import Store
from texts import STATE_TEXT, STATUS_TEXT, needs_user_text, reason_text, row_error_text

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
STATE_DB = Path(PROJECT_ROOT) / "runtime" / "state.db"
DEFAULT_PROFILE = "預設"
STATUS_COLORS = {"neutral": "gray", "ok": "#2E7D32", "error": "#C62828"}
CONNECT_WAIT_SEC = 45  # 按開始時等擴充功能連線的上限（MV3 alarm 最慢 30 秒喚醒一次）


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
        if result == "launched":
            self.status_var.set("已自動開啟 Chrome，等待擴充功能連線…")
        elif result == "not_found":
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

        # 共用參考圖資料夾
        ref = ttk.Frame(root)
        ref.grid(row=1, column=0, sticky="ew", **pad)
        ttk.Label(ref, text="共用人物參考圖資料夾：").pack(side="left")
        self.shared_ref_var = tk.StringVar()
        e = ttk.Entry(ref, textvariable=self.shared_ref_var, font=F)
        e.pack(side="left", fill="x", expand=True)
        b = ttk.Button(ref, text="選擇…", command=lambda: self._pick_dir(self.shared_ref_var))
        b.pack(side="left", padx=(4, 0))
        self._lockable += [e, b]

        # 佇列表格
        qf = ttk.LabelFrame(root, text=" 佇列（由上往下跑，最多 10 組） ", padding=6)
        qf.grid(row=2, column=0, sticky="ew", **pad)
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
                btn = ttk.Button(qf, text="…", width=3, style="Row.TButton",
                                 command=lambda var=v[key], p=picker: p(var))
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
            self.rows.append(v)

        # 節奏設定
        rf = ttk.LabelFrame(root, text=" 節奏 ", padding=6)
        rf.grid(row=3, column=0, sticky="ew", **pad)
        self.tabs_var = tk.IntVar(value=2)
        self.delay_min_var = tk.IntVar(value=30)
        self.delay_max_var = tk.IntVar(value=90)
        self.limit_wait_var = tk.IntVar(value=60)
        self.timeout_var = tk.IntVar(value=10)
        self.followup_var = tk.StringVar()
        # 不設實際上限（使用者要求）；數字框的 to 只是上下箭頭的範圍，也可以直接打字
        big = 10 ** 6
        specs = [("同時分頁", self.tabs_var, 1, big), ("間隔最短(秒)", self.delay_min_var, 0, big),
                 ("最長(秒)", self.delay_max_var, 0, big), ("上限等待(分)", self.limit_wait_var, 1, big),
                 ("單張逾時(分)", self.timeout_var, 1, big)]
        # 數字一行、補送文字一行，窄螢幕才不會被切掉
        line1, line2 = ttk.Frame(rf), ttk.Frame(rf)
        line1.pack(fill="x")
        line2.pack(fill="x", pady=(4, 0))
        for text, var, lo, hi in specs:
            ttk.Label(line1, text=text).pack(side="left", padx=(6, 2))
            sp = ttk.Spinbox(line1, from_=lo, to=hi, textvariable=var, width=5, font=F)
            sp.pack(side="left")
            self._lockable.append(sp)
        ttk.Label(line2, text="沒出圖時補送：").pack(side="left", padx=(6, 2))
        e = ttk.Entry(line2, textvariable=self.followup_var, font=FS)
        e.pack(side="left", fill="x", expand=True)
        self._lockable.append(e)

        # 操作按鈕
        bf = ttk.Frame(root)
        bf.grid(row=4, column=0, pady=6)
        self.btn_scan = ttk.Button(bf, text="掃描", command=self._scan, width=10)
        self.btn_start = ttk.Button(bf, text="▶ 開始", command=self._start, width=10)
        self.btn_pause = ttk.Button(bf, text="暫停", command=self._toggle_pause, width=10, state="disabled")
        self.btn_stop = ttk.Button(bf, text="停止", command=self._stop, width=10, state="disabled")
        self.btn_resume_limit = ttk.Button(bf, text="立即恢復", command=self._resume_limit, width=10, state="disabled")
        for b in (self.btn_scan, self.btn_start, self.btn_pause, self.btn_stop, self.btn_resume_limit):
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
        cols = ("md", "tag", "status", "reason")
        self.tree = ttk.Treeview(lf, columns=cols, show="headings", height=5)
        for c, text, w in (("md", "MD", 140), ("tag", "tag（檔名）", 200), ("status", "狀態", 80), ("reason", "原因", 320)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, stretch=c in ("tag", "reason"))
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        sb.grid(row=1, column=1, sticky="ns")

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

    def _all_vars(self):
        out = [self.shared_ref_var, self.tabs_var, self.delay_min_var, self.delay_max_var,
               self.limit_wait_var, self.timeout_var, self.followup_var]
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
            self.shared_ref_var.set(p.shared_ref_dir)
            self.tabs_var.set(p.tabs)
            self.delay_min_var.set(p.delay_min)
            self.delay_max_var.set(p.delay_max)
            self.limit_wait_var.set(p.limit_wait_min)
            self.timeout_var.set(p.job_timeout_min)
            self.followup_var.set(p.followup_text)
            for v, row in zip(self.rows, p.rows):
                v["enabled"].set(row.enabled)
                v["md_path"].set(row.md_path)
                v["out_dir"].set(row.out_dir)
                v["ref_dir"].set(row.ref_dir)
        finally:
            self._loading = False

    def _ui_to_profile(self) -> Profile:
        def num(var, default):
            try:
                return int(var.get())
            except (tk.TclError, ValueError):
                return default
        p = Profile(
            shared_ref_dir=self.shared_ref_var.get().strip(),
            tabs=num(self.tabs_var, 2), delay_min=num(self.delay_min_var, 30), delay_max=num(self.delay_max_var, 90),
            limit_wait_min=num(self.limit_wait_var, 60), job_timeout_min=num(self.timeout_var, 10),
            followup_text=self.followup_var.get().strip() or Profile().followup_text)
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

    def _clear_row(self, i):
        self._set_row(i, {"enabled": True, "md_path": "", "out_dir": "", "ref_dir": ""})

    def _pick_md(self, var):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("Markdown", "*.md"), ("全部檔案", "*.*")])
        if path:
            var.set(os.path.normpath(path))

    def _pick_dir(self, var):
        path = filedialog.askdirectory(parent=self.root)
        if path:
            var.set(os.path.normpath(path))

    # ---- 掃描與狀態清單 ----

    def _scan(self):
        p = self._ui_to_profile()
        jobs, errors = build_jobs(p.rows, p.shared_ref_dir)
        self._show_jobs(jobs, errors)

    def _show_jobs(self, jobs, errors):
        self.tree.delete(*self.tree.get_children())
        counts = {}
        for j in jobs:
            counts[j.status] = counts.get(j.status, 0) + 1
            self.tree.insert("", "end", iid=j.key, values=(
                j.md_path.name, j.tag, STATUS_TEXT.get(j.status, j.status), reason_text(j.reason)))
        summary = "　".join(f"{STATUS_TEXT[s]} {counts.get(s, 0)}" for s in ("ready", "running", "done", "skipped", "failed"))
        if errors:
            summary += "　｜　" + "；".join(row_error_text(e) for e in errors)
        self.lbl_summary.config(text=summary, foreground=STATUS_COLORS["error"] if errors else "")

    def _update_job(self, key, status, reason):
        if self.tree.exists(key):
            self.tree.set(key, "status", STATUS_TEXT.get(status, status))
            self.tree.set(key, "reason", reason_text(reason))
            if status == "running":
                self.tree.see(key)

    # ---- 執行控制 ----

    def _start(self):
        self._flush_save()
        p = self._ui_to_profile()
        jobs, errors = build_jobs(p.rows, p.shared_ref_dir)
        self._show_jobs(jobs, errors)
        if not any(j.status == "ready" for j in jobs):
            messagebox.showinfo("沒有可跑的圖", "目前沒有可以跑的段落，請看狀態清單的原因。")
            return
        if not self.bridge.connected(within_sec=60) and self._connect_deadline is None:
            # 先幫使用者開 Chrome（或等已開的 Chrome 喚醒擴充功能），連上後自動開始
            self._auto_open_chrome()
            self._connect_deadline = datetime.now().timestamp() + CONNECT_WAIT_SEC
            self.status_var.set("等待擴充功能連線，連上後自動開始…")
            self.btn_start.config(state="disabled")
            self.root.after(1000, self._wait_connect_then_start)
            return
        self._connect_deadline = None
        if not self.bridge.connected(within_sec=60):
            if not messagebox.askyesno("擴充功能未連線",
                                       "還沒偵測到 Chrome 擴充功能連線。\n請確認 Chrome 開著並已載入擴充功能。\n\n仍要開始嗎？"):
                return
        self.runner = Runner(p, self.bridge, self.events, self.store)
        self._paused = False
        self._set_running_ui(True)
        self.runner.start()

    def _wait_connect_then_start(self):
        if self._connect_deadline is None:
            return
        if self.bridge.connected() or datetime.now().timestamp() >= self._connect_deadline:
            self.btn_start.config(state="normal")
            self._start()  # 連上就直接跑；逾時則走原本的「仍要開始嗎？」詢問
            return
        self.root.after(1000, self._wait_connect_then_start)

    def _toggle_pause(self):
        if not self.runner:
            return
        if self._paused:
            self._flush_save()
            self.runner.resume(self._ui_to_profile())  # 暫停期間改的設定一起套用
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
                w.configure(state="readonly" if (w is self.cmb_profile and not running) else state)
            except tk.TclError:
                pass
        self.btn_scan.config(state=state)
        self.btn_start.config(state=state)
        self.btn_pause.config(state="normal" if running else "disabled", text="暫停")
        self.btn_stop.config(state="normal" if running else "disabled")
        self.btn_resume_limit.config(state="disabled")

    def _set_settings_editable(self, editable):
        """暫停／停止中開放改設定（節奏、補送文字、佇列）；設定檔切換仍鎖住。"""
        for w in self._lockable:
            if w in self._profile_widgets:
                continue
            try:
                w.configure(state="normal" if editable else "disabled")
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
