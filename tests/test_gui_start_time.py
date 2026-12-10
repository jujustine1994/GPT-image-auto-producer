from pathlib import Path
from datetime import datetime, timedelta
import tkinter as tk

import pytest

import gui


class ConnectedBridge:
    def connected(self, **kwargs):
        return True


@pytest.fixture(scope="module")
def tk_root():
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def app(tmp_path, monkeypatch, tk_root):
    monkeypatch.setattr(gui, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(gui, "STATE_DB", tmp_path / "state.db")
    monkeypatch.setattr(gui, "RUNTIME_DIR", tmp_path / "runtime")  # 金鑰檔不寫進專案
    monkeypatch.setattr(gui.ToolApp, "_auto_open_chrome", lambda self: None)
    root = tk.Toplevel(tk_root)
    root.withdraw()
    tool = gui.ToolApp(root, ConnectedBridge())
    out = tmp_path / "out"
    out.mkdir()
    md = tmp_path / "test.md"
    md.write_text("### test\n- 參考圖片：無\n- 底圖：無\n- 已處理：\n\n```prompt\nA tree\n```\n", encoding="utf-8")
    tool.rows[0]["md_path"].set(str(md))
    tool.rows[0]["out_dir"].set(str(out))
    yield tool
    # 不呼叫使用者的關閉確認，也不留下排程 callback。
    for callback in root.tk.call("after", "info"):
        root.after_cancel(callback)
    tool.store.close()
    root.destroy()


def test_reservation_does_not_start_early_and_can_be_cancelled(app):
    app.start_mode_var.set("倒數開始")
    app.start_delay_var.set("60")
    app._request_start()
    assert app.runner is None
    assert app._scheduled_at > datetime.now() + timedelta(minutes=59)
    assert str(app.cmb_mode["state"]) == "disabled"
    assert str(app.btn_cancel_schedule["state"]) == "normal"
    app._cancel_schedule()
    assert app._scheduled_at is None
    assert app._schedule_after is None
    assert str(app.btn_start["state"]) == "normal"
    assert str(app.cmb_mode["state"]) == "readonly"
    app._check_schedule()
    assert app.runner is None


def test_image_sync_confirms_paths_and_threshold_before_writing(app, monkeypatch):
    md = Path(app.rows[0]["md_path"].get())
    out = Path(app.rows[0]["out_dir"].get())
    (out / "test.png").write_bytes(b"image")
    prompts = []
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda title, message, **kw: prompts.append((message, kw)) or len(prompts) == 1)
    app.sync_row_var.set(0)
    before = md.read_bytes()
    app._sync_image_status()
    assert md.read_bytes() == before
    assert len(prompts) == 2 and str(md.resolve()) in prompts[0][0] and str(out.resolve()) in prompts[0][0]
    assert "true：1" in prompts[1][0] and "false：0" in prompts[1][0]
    assert prompts[1][1]["default"] == "no"


def test_image_sync_unavailable_when_paused_or_scheduled(app, monkeypatch):
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: pytest.fail("must not ask"))
    app.runner = object()
    app._paused = True
    app._sync_image_status()
    app.runner = None
    app._scheduled_at = datetime.now()
    app._sync_image_status()
    app._scheduled_at = None


@pytest.mark.parametrize("changed,requires_confirmation", [(2, False), (3, True)])
def test_image_sync_thirty_percent_boundary(app, monkeypatch, changed, requires_confirmation):
    md = Path(app.rows[0]["md_path"].get())
    out = Path(app.rows[0]["out_dir"].get())
    original = "".join(f"### tag{i}\n- 已處理：\n" for i in range(10))
    md.write_text(original, encoding="utf-8")
    for i in range(changed):
        (out / f"tag{i}.png").write_bytes(b"img")
    questions, summaries = [], []
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: questions.append(a) or True)
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *a, **k: summaries.append(a))
    app.sync_row_var.set(0)
    app._sync_image_status()
    assert len(questions) == (2 if requires_confirmation else 1)
    assert md.read_text(encoding="utf-8").count("已處理：true") == changed
    assert len(summaries) == 1


def test_due_reservation_starts_once_instead_of_rescheduling(app, monkeypatch):
    class IdleRunner:
        def __init__(self, *args, **kwargs):
            self.starts = 0

        def start(self):
            self.starts += 1

    monkeypatch.setattr(gui, "Runner", IdleRunner)
    app.start_mode_var.set("指定時間")
    app.start_clock_var.set("0300")
    app._request_start()
    assert app._scheduled_at is not None
    app._scheduled_at = datetime.now() - timedelta(seconds=1)
    app._check_schedule()
    assert app._scheduled_at is None
    assert app.runner.starts == 1
    app._check_schedule()
    assert app.runner.starts == 1
    assert str(app.cmb_start_mode["state"]) == "disabled"


def test_invalid_time_does_not_arm_reservation(app, monkeypatch):
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *args, **kwargs: None)
    app.start_mode_var.set("指定時間")
    app.start_clock_var.set("25:00")
    app._request_start()
    assert app._scheduled_at is None
    assert app.runner is None
    assert str(app.btn_start["state"]) == "normal"


@pytest.mark.parametrize("mode", ["Grok mode", "Gemini mode"])
def test_grok_and_gemini_modes_can_arm_reservation(app, mode):
    app.mode_var.set(mode)
    app._update_mode_ui()
    assert str(app.btn_start["state"]) == "normal"
    app.start_mode_var.set("倒數開始")
    app._request_start()
    assert app._scheduled_at is not None
    assert app.runner is None


def test_due_reservation_rescans_md_before_starting(app, monkeypatch):
    from pathlib import Path
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *args, **kwargs: None)
    app.start_mode_var.set("倒數開始")
    app._request_start()
    md = Path(app.rows[0]["md_path"].get())
    md.write_text(md.read_text(encoding="utf-8").replace("已處理：", "已處理：true"), encoding="utf-8")
    app._scheduled_at = datetime.now() - timedelta(seconds=1)
    app._check_schedule()
    assert app._scheduled_at is None
    assert app.runner is None
    assert str(app.btn_start["state"]) == "normal"


def test_declining_close_keeps_reservation(app, monkeypatch):
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *args, **kwargs: False)
    app.start_mode_var.set("倒數開始")
    app._request_start()
    target = app._scheduled_at
    app._on_close()
    assert app._scheduled_at == target
    assert app.root.winfo_exists()


# ---- 狀態清單勾選（共用上面的 GUI fixture；Tk 只能建一個 root，所以放同一檔）----


def three_sections(app):
    md = Path(app.rows[0]["md_path"].get())
    md.write_text("".join(f"### {t}\n- 參考圖片：無\n- 底圖：無\n- 已處理：\n\n```prompt\np {t}\n```\n\n" for t in "abc"),
                  encoding="utf-8")
    app._scan()


def marks(app):
    return [app.tree.set(k, "run") for k in app.tree.get_children()]


def test_start_from_n_unchecks_earlier_and_select_all_restores(app):
    three_sections(app)
    assert [app.tree.set(k, "no") for k in app.tree.get_children()] == ["1", "2", "3"]
    app.start_from_var.set(3)
    app._select_from()
    assert marks(app) == ["☐", "☐", "☑"]
    assert [j.status for j in app._jobs] == ["skipped", "skipped", "ready"]
    app._scan()  # 重新掃描保留勾選
    assert marks(app) == ["☐", "☐", "☑"]
    app._select_all()
    assert marks(app) == ["☑", "☑", "☑"]


def test_start_passes_unchecked_keys_to_runner(app, monkeypatch):
    captured = {}

    class IdleRunner:
        def __init__(self, *args, excluded=(), **kwargs):
            captured["excluded"] = set(excluded)

        def start(self):
            pass

    monkeypatch.setattr(gui, "Runner", IdleRunner)
    three_sections(app)
    app.start_from_var.set(2)
    app._select_from()
    app._start()
    assert captured["excluded"] == {app._jobs[0].key}


def test_selection_locked_while_running(app):
    three_sections(app)
    app.runner = object()
    app._paused = False
    assert not app._selection_editable()
    app._paused = True
    assert app._selection_editable()
    app.runner = None


# ---- 生圖方式分頁與 Wiro ----

def test_engine_tab_and_wiro_settings_saved_in_profile(app):
    app.nb.select(1)
    app.wiro_model_var.set("bytedance/seedream-v5-pro")
    app._set_wiro_param("bytedance/seedream-v5-pro", "resolution", "2k")
    p = app._ui_to_profile()
    assert p.engine == "wiro" and p.wiro_model == "bytedance/seedream-v5-pro"
    assert p.wiro_params["bytedance/seedream-v5-pro"]["resolution"] == "2k"
    app._profile_to_ui(p)
    assert app._engine() == "wiro"
    labels = [w.get() for w in app._wiro_param_widgets if hasattr(w, "get")]
    assert "2k" in labels


def test_wiro_start_requires_key(app, monkeypatch):
    shown = []
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *a, **k: shown.append(a))
    app.nb.select(1)
    app.wiro_key_var.set("")
    app._start()
    assert app.runner is None and shown


def test_wiro_start_uses_wiro_runner_and_locks_other_tab(app, monkeypatch):
    captured = {}

    class IdleWiro:
        def __init__(self, p, client, *args, excluded=(), max_jobs=0, **kwargs):
            captured.update(model=client.model, params=client.params, max_jobs=max_jobs)

        def start(self):
            pass

    monkeypatch.setattr(gui, "WiroRunner", IdleWiro)
    app.nb.select(1)
    app.wiro_key_var.set("K")
    app.wiro_model_var.set("bytedance/seedream-v4")
    app.max_jobs_var.set(5)
    app._start()
    assert captured == {"model": "bytedance/seedream-v4",
                        "params": {"size": "2048x2048", "watermark": "false", "maxImages": "1"}, "max_jobs": 5}
    assert str(app.nb.tab(0, "state")) == "disabled"
    app._set_running_ui(False)
    app.runner = None
    assert str(app.nb.tab(0, "state")) == "normal"


def test_web_start_passes_max_jobs(app, monkeypatch):
    captured = {}

    class IdleRunner:
        def __init__(self, *args, excluded=(), max_jobs=0, **kwargs):
            captured["max_jobs"] = max_jobs

        def start(self):
            pass

    monkeypatch.setattr(gui, "Runner", IdleRunner)
    app.nb.select(0)
    app.max_jobs_var.set(3)
    app._start()
    assert captured["max_jobs"] == 3


def test_random_order_control_roundtrips_profile(app):
    from profiles import load_profile, Profile
    assert app._ui_to_profile().random_order is False
    app.order_combo.set("隨機")
    app._flush_save()
    assert load_profile(gui.PROFILES_DIR, app.profile_name).random_order is True
    app._profile_to_ui(Profile(random_order=True))
    assert app.order_combo.get() == "隨機"
    app._profile_to_ui(Profile())
    assert app.order_combo.get() == "依序"
    app._set_running_ui(True)
    assert str(app.order_combo.cget("state")) == "disabled"
    app._set_settings_editable(True)
    assert str(app.order_combo.cget("state")) == "readonly"
    app._set_running_ui(False)
    assert str(app.order_combo.cget("state")) == "readonly"


def test_r18_settings_dialog_opens(app):
    app.r18_retry_limit_var.set(2)
    app.r18_retry_text_var.set("自訂被拒重試")
    app.r18_keywords_var.set("自訂詞1, 自訂詞2")
    app.prompt_prefix_gpt_var.set("GPT前綴")
    app.prompt_prefix_grok_var.set("Grok前綴")
    app.prompt_prefix_gemini_var.set("Gemini前綴")
    app._show_settings_dialog()
    dlg = app._settings_window
    assert dlg.winfo_exists()
    assert dlg.title() == "設定"
    dlg.destroy()


def test_quota_keywords_settings_save(app):
    from tkinter import ttk
    from profiles import load_profile
    app._show_settings_dialog()
    dlg = app._settings_window

    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from descendants(child)

    widgets = list(descendants(dlg))
    editor = next(w for w in widgets if w.winfo_name() == "limit_keywords")
    editor.delete("1.0", "end")
    editor.insert("1.0", "額度不足, 重新開放")
    next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "儲存設定").invoke()
    assert load_profile(gui.PROFILES_DIR, app.profile_name).limit_keywords == "額度不足, 重新開放"


def test_failure_settings_save_and_scan(app):
    from tkinter import ttk
    from profiles import load_profile
    md = Path(app.rows[0]["md_path"].get())
    md.write_text(md.read_text(encoding="utf-8").replace("- 已處理：\n", "- 已處理：\n- 失敗次數：3\n"), encoding="utf-8")
    app._scan()
    assert app._jobs[0].reason == "failure_limit"
    app._show_settings_dialog(initial_tab="failures")
    dlg = app._settings_window

    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from descendants(child)

    widgets = list(descendants(dlg))
    notebook = next(w for w in widgets if isinstance(w, ttk.Notebook))
    assert "失敗次數" in notebook.tab(notebook.select(), "text")
    spin = next(w for w in widgets if isinstance(w, ttk.Spinbox) and w.winfo_name() == "failure_limit")
    spin.set("0")
    next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "儲存設定").invoke()
    assert app._ui_to_profile().failure_limit == 0
    assert load_profile(gui.PROFILES_DIR, app.profile_name).failure_limit == 0
    app._scan()
    assert app._jobs[0].status == "ready"


def test_path_entries_scroll_to_right_end_and_preserve_manual_editing(app, monkeypatch):
    from profiles import Profile, QueueRow
    long_base = r"C:\Users\CTH\Documents\Game\VeryLongProjectName\SubFolder\NestedFolder\AnotherLevel"
    long_shared = long_base + r"\SharedCharactersReferenceFolder\SubDirectory"
    long_md = long_base + r"\prompts\chapter_01_very_long_filename.md"
    long_out = long_base + r"\outputs\chapter_01_output_folder"
    long_ref = long_base + r"\refs\chapter_01_reference_folder"

    app.root.deiconify()
    app.root.geometry("1100x850")
    app.root.update()

    p = Profile(shared_ref_dir=long_shared, rows=[QueueRow(md_path=long_md, out_dir=long_out, ref_dir=long_ref)])
    app._profile_to_ui(p)
    app.root.update()

    # 共用參考圖與第 1 列三個路徑框皆應捲動至最右側（顯示檔名／末層資料夾）
    shared_entry = app._path_entries[0]
    md_entry, out_entry, ref_entry = app._path_entries[1:4]
    for entry in (md_entry, out_entry, ref_entry):
        lo, hi = entry.xview()
        assert lo > 0.0
        assert hi == pytest.approx(1.0)
    assert shared_entry.xview()[1] == pytest.approx(1.0)

    # 視窗縮窄後仍維持靠右顯示
    app.root.geometry("900x850")
    app.root.update()
    for entry in (shared_entry, md_entry, out_entry, ref_entry):
        lo, hi = entry.xview()
        assert lo > 0.0
        assert hi == pytest.approx(1.0)

    # 聚焦編輯中改動內容時不搶回捲動；離開焦點後自動捲回最右邊
    md_entry.focus_force()
    app.root.update()
    assert md_entry.focus_get() is md_entry
    md_entry.icursor(0)
    md_entry.xview(0)
    app.root.update()
    md_entry.insert(0, "X")
    app.root.update()
    assert md_entry.xview()[0] == pytest.approx(0.0)
    out_entry.focus_force()
    app.root.update()
    assert md_entry.xview()[1] == pytest.approx(1.0)

    # 即使原本聚焦在欄位上，透過選擇對話框或上下移動列仍會強制捲回最右邊
    md_entry.focus_force()
    md_entry.xview(0)
    app.root.update()
    monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **kw: long_base + r"\picked_new_file.md")
    app._pick_md(app.rows[0]["md_path"], md_entry)
    app.root.update()
    assert md_entry.xview()[1] == pytest.approx(1.0)

    app._move_row(0, 1)
    app.root.update()
    row2_md_entry = app._path_entries[4]
    assert row2_md_entry.xview()[1] == pytest.approx(1.0)


def test_max_jobs_apply_button_and_status(app):
    assert app.lbl_max_jobs_status.cget("text") == "已套用：不限"
    assert app._applied_max_jobs == 0

    app.max_jobs_var.set(5)
    assert app.lbl_max_jobs_status.cget("text") == "未套用（目前：不限）"
    assert app._applied_max_jobs == 0

    app.btn_apply_max_jobs.invoke()
    assert app._applied_max_jobs == 5
    assert app.lbl_max_jobs_status.cget("text") == "已套用：最多 5 張"

    # 清空輸入顯示未套用，按套用歸零回不限
    app.max_jobs_input.delete(0, "end")
    assert app.lbl_max_jobs_status.cget("text") == "未套用（目前：最多 5 張）"
    app.btn_apply_max_jobs.invoke()
    assert app._applied_max_jobs == 0
    assert app.max_jobs_input.get() == "0"
    assert app.lbl_max_jobs_status.cget("text") == "已套用：不限"

    # 執行中鎖住、暫停開放、結束解鎖
    app._set_running_ui(True)
    assert str(app.btn_apply_max_jobs.cget("state")) == "disabled"
    app._set_settings_editable(True)
    assert str(app.btn_apply_max_jobs.cget("state")) == "normal"
    app._set_running_ui(False)
    assert str(app.btn_apply_max_jobs.cget("state")) == "normal"
