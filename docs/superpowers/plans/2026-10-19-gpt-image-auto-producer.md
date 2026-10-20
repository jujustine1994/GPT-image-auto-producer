# GPT Image Auto Producer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 一個雙擊啟動的 Windows 工具（tkinter），透過裝在使用者日常 Chrome 的 MV3 擴充功能，把多份 MD 規格裡的 prompt 逐張丟進 ChatGPT 產圖、存檔改名、寫回 `已處理：true`。

**Architecture:** Python 端 = tkinter GUI + 背景 runner 執行緒 + 本機 HTTP 橋接（沿用 Civit Helper 的 `/poll`、`/result` 協定）。擴充功能只執行「短指令」（開分頁、送出、查狀態、取圖），一次一個；多分頁併發由 Python runner 交錯派短指令達成。所有可離線測的邏輯（MD 解析、寫回、排程、設定檔、存圖、橋接）是純 Python 模組，有 pytest。

**Tech Stack:** Python 3.13（uv，venv 在 `%USERPROFILE%\venvs\GPT image auto producer\`）、tkinter、Pillow、pytest、Chrome MV3（純 JS，不打包）。

**Spec:** `docs/superpowers/specs/2026-10-19-gpt-image-auto-producer-design.md`

**參考實作（唯讀）：** `C:\Users\CTH\Documents\Code\Civit helper`：`civit_helper/bridge.py`、`extension/worker.js`、`extension/popup.js`、`tests/test_bridge.py`

## Global Constraints

- 規則檔 `C:\Users\CTH\.claude\project-rules\windows-tool.md` 全部適用；建啟動器前讀 `windows-tool\windows-tool-pitfalls.md`、`windows-tool\windows-tool-templates.md`
- 根目錄只放：`GPT圖片產生器啟動器.bat`、`launcher.ps1`（UTF-8 BOM）、`README.md`、`.gitignore`、`requirements.txt`、`requirements_test.txt`；程式碼在 `src/`、擴充功能在 `extension/`、文件在 `docs/`、測試在 `tests/`
- venv：`$VenvPath = Join-Path $env:USERPROFILE "venvs\GPT image auto producer"`，`uv venv "$VenvPath" --python 3.13`；不檢查系統 Python、不用 winget 裝 Python
- `requirements.txt` 只有 `Pillow`；`requirements_test.txt` 只有 `pytest`
- `logs/app.log`：單檔累積、英文、`=== YYYY-MM-DD HH:MM:SS <task> | <settings> ===` 開頭行、`[HH:MM:SS] [LEVEL] msg`、每次寫入開→寫→關、`except OSError: pass`、錯誤只記 exception 類型／status／重試次數；不記 prompt 全文、圖片網址、token
- CTH banner：從 `signature.md` Python 區段一字不改貼進 `src/main.py`；README 頂端貼 README 版 banner，並寫 `規則檔: windows-tool.md`
- tkinter 字型常數 `F/FS/FB/FM` 照 `tkinter-ui/INDEX.md`，最小 11pt；從 `tkinter-ui/skeleton.py` 起手
- 資料與顯示分離：MD 欄位名、狀態代碼是資料常數（英文代碼存、中文只在 `texts.py` 顯示）
- `.gitignore`：`venv/`、`__pycache__/`、`*.pyc`、`.env`、`*.log`、`logs/`、`cache/`、`runtime/`、`profiles/`、`extension/local-config.json`
- 本機 port：`43191`；token/origin 標頭：`X-GIP-Token`、`X-GIP-Origin`；擴充功能名稱 `GPT Image Producer`
- ChatGPT 入口固定 `https://chatgpt.com/`；分頁 marker key `gip-owned`
- 節奏預設：同時分頁 2（1～6）、送出間隔 30～90 秒（全域共用計時）、上限預設等待 60 分鐘（恢復時間另加 2 分鐘緩衝）、單張逾時 10 分鐘；補送文字預設 `請直接生成圖片，不要提問。`
- 專案非 git repo：本計畫不做 commit（使用者未要求 git）；每個 task 以「測試全綠」為完成點

## Review Focus

1. MD 是 CRLF 或帶 BOM → 寫回後其餘位元組完全不變（Task 1 測試 `test_writeback_preserves_crlf_and_bom`）
2. MD 在工具讀取後、寫回前被改動（段落位置移動）→ 以 tag 重新定位，仍只改那一行；tag 已不存在 → 不寫、回報錯誤（Task 1 `test_writeback_relocates_by_tag`、`test_writeback_missing_tag_raises`）
3. 參考圖代碼大小寫不同（`Tirana dressed.png` vs `tirana dressed`）→ 視為缺圖，不能因 Windows 不分大小寫而通過（Task 2 `test_ref_lookup_is_case_sensitive`）
4. 輸出資料夾或參考圖資料夾不存在／MD 路徑錯誤 → 該列標錯、其他列照跑，不崩潰（Task 2 `test_missing_md_file_marks_row_error`）
5. 撞上限時其他分頁仍在產圖 → 已送出的照常收圖存檔，只停派新工作；撞上限那張回到可派狀態而非失敗（Task 4 `test_limit_pauses_dispatch_but_keeps_inflight`）

---

## Plan Review Revisions（2026-10-19，審稿後追加，優先於下方各 task 的原文）

1. **停止＝暫停＋收尾**：`stop()` 設 `paused=True, stopping=True`；`scheduler.running` 清空後才 `closeTabs`＋`finished`。測試：stop 時有一張 generating，仍會存檔後才關分頁。
2. **MD 解析認 prompt 圍欄**：`parse_spec` 與 `mark_done` 在 ` ```prompt `…` ``` ` 內不認標題與欄位。測試：prompt 內含 `### x`、`- 狀態：待審`、`- 已處理：` 仍正確。
3. **寫回失敗不重產**：`os.replace` 重試 5 次（0.2s 起倍增），`save_png`、`mark_done`、`save_profile` 都用同一個 `atomic_replace(tmp, dest)`（放 `src/fsutil.py`）。最終失敗 → `on_failed("writeback_failed")`＋全域暫停 `needs_user`。runner 另有 `done_this_run` 集合，`next_job` 排除。測試：mark_done 丟例外 → 只 submit 一次。
4. **狀態判斷看「新回覆」**：`submit`／`followUp` 回傳 `turnCount`（`[data-turn-key]` 數量）；`status(tabId, afterTurn)` 在 turn 數 ≤ afterTurn 或最後一個 turn 未 complete、或有停止鈕／`image-gen-loading` 時回 `generating`。`text`／`image` 需連續兩次相同讀值（間隔 ≥5 秒）才採用。`image` 需 `img.complete && naturalWidth>0`。測試：followUp 後立即回舊 `text` 不會判失敗。
5. **Slot 模型＋逐指令逾時**：runner 內 `Slot{tab_id, job_key, sent_at, last_status_at, after_turn, followed_up, conv_url, stable:(state,count)}`。逾時：`submit` 240s、`fetchImage` 60s、`status` 20s、`openTab` 60s、其他 30s。worker 在按送出前再檢查 `expiresAt`，過期 `fail('EXPIRED')`。新增 `closeTab(tabId)`；submit／status 出錯一律關掉該分頁、丟棄 slot，不重用。測試：submit 丟 BridgeError → 該分頁被關、下一張開新分頁。
6. **錯誤代碼表**：`LIMIT`（message=頁面文字）、`NEEDS_USER`（message ∈ `login`/`challenge`/`composer_missing`/`upload_input_missing`/`tool_missing`/`composer_mismatch`）、`UPLOAD_FAILED`、`TAB_CLOSED`、`WRONG_TAB`、`EXPIRED`。runner：LIMIT → `on_limit`；NEEDS_USER → 該張退回（`on_finished`，不算失敗）＋全域暫停；其他 → `on_failed("error")`。測試：submit→LIMIT、submit→NEEDS_USER。
7. **needs_user 釋放 slot**：關分頁、`on_finished`、事件只發一次、等使用者按「繼續」。
8. **大結果不進 storage.session**：`status`／`fetchImage`／`ping` 結果直接 POST；其他存 `pendingResult` 時包 try/catch，失敗就直接 POST。
9. **背景分頁節流**：頁面內函式都是單步（定位/設值/讀狀態後立即 return），等待迴圈放在 worker（重複短 `executeScript`）。每個工具分頁各開一個最小化視窗，讓它是該視窗的 active tab。
10. **prompt 輸入**：focus ProseMirror、游標移到最後、派發 `paste` ClipboardEvent（text/plain）。送出前比對編輯器文字（去掉工具標籤文字、空白正規化）等於 prompt，不符 → `NEEDS_USER/composer_mismatch`。
11. **連線燈**：`/result` 也更新 `last_seen`；有指令在等待中也視為已連線；`connected(within_sec=15)`。
12. **對話網址**：status 回傳的 `conversationUrl` 第一次含 `/c/` 時才 `store.set_conversation`。
13. **關閉不卡住**：`Bridge.cancel_all()` 讓等待中的 command 立刻以 `BridgeError(code="CANCELLED")` 結束；`Runner.stop()` 後 GUI `join(timeout=5)`。每次按開始建立新的 Runner 與 Scheduler，profile 傳入副本。
14. **完成狀態疊加**：runner 發 `scan` 前把 `done_this_run`、`failed_this_run`（含原因）、running 疊加到 jobs 上。
15. 時間轉換：`parse_reset_time(datetime.fromtimestamp(clock()))` 回傳值 `.timestamp()` 後給 scheduler。
16. 原因代碼常數：mdspec `MD_REASONS=("processed","pending_review","empty_prompt","cast_tbd")`；jobs `JOB_REASONS=("base_missing","base_unknown","missing_ref","row_error")`（帶參數的用 `code:detail`）；runner `RUN_REASONS=("no_image","refused","timeout","tab_lost","error","writeback_failed")`。
17. `Job.key` 用 `os.path.normcase(str(Path(md_path).resolve()))+"|"+tag`。
18. runner 自己寫 app.log；`("log", line)` 事件只給 GUI 顯示，GUI 不再寫檔。
19. submit 失敗也呼叫 `on_sent`（間隔照算）。
20. `mark_done` 用 `splitlines(keepends=True)`，測試混合 CRLF/LF。
22. **【使用者決定】開新對話時必須選頂部「對話」，不可是「工作」**：submit 在選建立圖片工具之前，確認頂部模式切換是「對話」（文字 `["對話","Chat"]`），不是就點它並等切換完成；找不到切換鈕 → `NEEDS_USER/mode_switch_missing`。選中狀態判斷依實測（aria-pressed／aria-selected／data-state）。
21. Bridge 測試加：Python 逾時後晚到的 `/result` 回 409，且不影響下一個指令。

### ChatGPT DOM 實測結果（2026-10-19，zh-TW 介面，Plus 帳號）
- 輸入框：`.ProseMirror[contenteditable="true"]`（form 內）；paste 事件可正確插入多行文字並保留縮排
- 建立圖片工具：點 form 內「新增檔案和更多內容」按鈕（aria-label 本地化，改用「form 內第一個 `aria-haspopup` 按鈕或含 plus 圖示的按鈕」不可靠 → 以 aria-label 清單 `["新增檔案和更多內容","Add files and more"]` 比對）→ 選單項目文字 `["製作圖像","Create image"]` 的 button。選取後編輯器內出現 `span[data-system-hint-type="picture_v2"]`（語言無關，用來確認已選取）
- 上傳：`form input[type=file][accept="image/*"][multiple]`（aria 附加相片）；設 files＋`change` 後出現 `form img` 縮圖與 `移除 <檔名>` 按鈕；完成指標：縮圖數＝上傳數且 form 內 `circle`（進度圈）數回到上傳前基準
- 送出鈕：`form button[type=submit]`
- 生成中：form 內 aria-label ∈ `["停止","Stop","停止產生","Stop generating"]` 的按鈕，或 `[data-testid="image-gen-loading-game-board"]`
- 對話 turn：`[data-turn-key]`（一個 turn 含使用者＋助理）；完成狀態 `[data-talvt-turn-state="complete"]`；使用者區塊 `[data-chatgpt-search-unit-key$=":user"]`
- 生成圖：最後一個 turn 內、不在使用者區塊內的 `img`（alt `產生的圖片 N`／`Generated image N`），src 為 `blob:`，在頁面內 `fetch(src)` 可取得原尺寸 PNG（實測 1024×1536、約 1.6 MB）→ 不需額外 host 權限
- 拒絕範例文字：「…判定涉及色情內容並阻擋…」「圖像生成失敗」，並有「再試一次」按鈕
- 上限範例（Work 額度，非產圖）：`form aside[role=status]` 內「你的工作使用量暫時已用完…於 星期日 重置」→ 上限偵測同時看 `form aside[role=status]` 與最後回覆文字；`parse_reset_time` 加支援「星期X／週X」與英文星期（視為該日 00:00）

---

## File Structure

| 檔案 | 責任 |
|---|---|
| `src/mdspec.py` | 解析 MD → `Section` 清單；判定 MD 層級的不跑條件；寫回 `已處理：true` |
| `src/jobs.py` | 佇列列（`QueueRow`）＋檔案系統 → `Job` 清單（含參考圖路徑、底圖、跳過/失敗原因） |
| `src/profiles.py` | 專案設定檔 JSON 讀寫、上次使用的設定檔 |
| `src/scheduler.py` | 純狀態機：挑下一張、送出間隔閘門、上限暫停、本輪失敗集合；時間由呼叫端注入 |
| `src/limits.py` | 從上限訊息文字解析恢復時間 |
| `src/imaging.py` | 圖片位元組 → PNG 原子寫入 |
| `src/store.py` | SQLite 進行中紀錄（`runtime/state.db`）、`RunLock` |
| `src/logger.py` | `logs/app.log` 寫入（`_find_project_root()` 往上找 `launcher.ps1`） |
| `src/bridge.py` | 本機 HTTP 橋接（改寫自 Civit），`Bridge.command(op, timeout, **args)` |
| `src/runner.py` | 背景執行緒：串起 jobs/scheduler/bridge/imaging/mdspec，發事件給 GUI |
| `src/texts.py` | 介面文字、狀態代碼 → 中文 |
| `src/gui.py` | tkinter 視窗 |
| `src/main.py` | 入口：banner → `gui.run()` |
| `extension/manifest.json`、`worker.js`、`chatgpt.js`、`popup.html`、`popup.js` | 擴充功能；所有 ChatGPT 頁面元素定位與判斷只在 `chatgpt.js` |

---

### Task 1: MD 解析與寫回（`src/mdspec.py`）

**Files:**
- Create: `src/mdspec.py`, `tests/test_mdspec.py`, `tests/__init__.py`, `requirements.txt`, `requirements_test.txt`, `.gitignore`
- 建 venv 並安裝 requirements＋requirements_test（指令見 Global Constraints）

**Interfaces:**
- Produces:
  - 常數 `FIELD_CAST="出場人物"`, `FIELD_BASE="底圖"`, `FIELD_DONE="已處理"`, `FIELD_STATUS="狀態"`
  - `@dataclass(frozen=True) class Section: tag:str; fields:dict[str,str]; prompt:str; cast:list[str]|None; cast_tbd:bool; base:str|None; done:bool; line_no:int`（`cast=None` 代表 `無`；`base=None` 代表 `無` 或空）
  - `class SpecError(Exception)`（重複 tag 時 raise，訊息含 tag）
  - `parse_spec(text:str) -> list[Section]`
  - `md_skip_reason(s:Section) -> str|None`，回傳代碼之一：`"processed"`, `"pending_review"`, `"empty_prompt"`, `"cast_tbd"`；可跑回 `None`（底圖存在與否由 Task 2 判斷）
  - `mark_done(path:Path, tag:str) -> None`；tag 不存在 raise `SpecError`

解析規則照 spec §4：標題 `### ` 後去掉結尾的 `（一般）` 或 ` ★ 精緻`（regex 去掉 `\s*(（[^）]*）|★.*)$`）並 strip；只認無縮排的 `- 名稱：值`；prompt 區塊為單獨一行 ` ```prompt ` 到單獨一行 ` ``` `；出場人物取全形 `；` 前，`、` 分割、各自 strip；`無`→`cast=None`，`待填`→`cast_tbd=True`；底圖 `無` 或空 → `None`；狀態含 `待審` → `pending_review`；已處理 strip 後等於 `true` → done。

- [ ] **Step 1: 寫失敗測試** `tests/test_mdspec.py`，fixture 字串 `SAMPLE` 含檔頭＋三段：
  - `### cg ch04_03（一般）`：出場人物 `lido base、tirana dressed、enemy dragon；備註`、底圖 `無`、已處理空、有縮排子項 `  - 子項：不算`、prompt 兩行
  - `### cg ch04_04 ★ 精緻`：底圖 `cg ch04_03`、出場人物 `無`、已處理 `true`
  - `### cg ch04_05`：狀態 `待審草案`、出場人物 `待填`、prompt 區塊空

  測試：
  ```python
  def test_parse_tags_strip_grade_marks(): assert [s.tag for s in parse_spec(SAMPLE)] == ["cg ch04_03","cg ch04_04","cg ch04_05"]
  def test_header_before_first_section_ignored(): ...  # 檔頭裡的 "- 出場人物：x" 不影響
  def test_cast_codes_and_note(): assert parse_spec(SAMPLE)[0].cast == ["lido base","tirana dressed","enemy dragon"]
  def test_indented_subitems_not_fields(): assert "子項" not in parse_spec(SAMPLE)[0].fields
  def test_prompt_verbatim(): assert parse_spec(SAMPLE)[0].prompt == "第一行\n  第二行 保留縮排"
  def test_cast_none_and_tbd(): s=parse_spec(SAMPLE); assert s[1].cast is None and s[2].cast_tbd
  def test_base_tag(): assert parse_spec(SAMPLE)[1].base == "cg ch04_03" and parse_spec(SAMPLE)[0].base is None
  def test_skip_reasons(): assert [md_skip_reason(s) for s in parse_spec(SAMPLE)] == [None,"processed","pending_review"]
  def test_empty_prompt_reason(): ...  # 狀態空、已處理空、prompt 空 → "empty_prompt"
  def test_duplicate_tag_raises(): with pytest.raises(SpecError): parse_spec(SAMPLE + "\n### cg ch04_03\n- 已處理：\n")
  def test_field_order_free(): ...  # 已處理 寫在 出場人物 前面也能解析
  def test_writeback_only_changes_done_line(tmp_path): # mark_done 後，與原文逐行比對只有那一行從 "- 已處理：" 變 "- 已處理：true"
  def test_writeback_preserves_crlf_and_bom(tmp_path): # 寫入 b"\xef\xbb\xbf" + SAMPLE.replace("\n","\r\n").encode()，mark_done 後 bytes == 預期（只差那行）
  def test_writeback_relocates_by_tag(tmp_path): # 先 parse，再在檔案最前面插入 5 行，再 mark_done → 改的是正確段落
  def test_writeback_missing_tag_raises(tmp_path): with pytest.raises(SpecError): mark_done(p, "nope")
  def test_writeback_existing_value_overwritten(tmp_path): # 已處理 原本是 "  " 空白 → 變 "true"
  ```

- [ ] **Step 2:** `& "$VenvPython" -m pytest tests/test_mdspec.py -v` → FAIL（module not found）
- [ ] **Step 3:** 實作 `src/mdspec.py`。寫回：以 bytes 讀檔，偵測 BOM 與換行符號，解碼後逐行找 tag 所在段落內第一條無縮排 `- 已處理：` 行，只替換該行內容，用相同換行與 BOM 編回 bytes，寫到同資料夾暫存檔後 `os.replace`。tests 用 `sys.path` 加 `src`（在 `tests/conftest.py` 處理）。
- [ ] **Step 4:** 跑測試 → 全 PASS

---

### Task 2: 佇列列 → Job（`src/jobs.py`）

**Files:** Create `src/jobs.py`, `tests/test_jobs.py`

**Interfaces:**
- Consumes: Task 1 `parse_spec`, `md_skip_reason`, `Section`, `SpecError`
- Produces:
  - `@dataclass class QueueRow: enabled:bool=True; md_path:str=""; out_dir:str=""; ref_dir:str=""`（`ref_dir` 空 = 用共用）
  - `@dataclass class Job: row_index:int; md_path:Path; out_dir:Path; tag:str; prompt:str; images:list[Path]; status:str; reason:str|None`；`key` property = `f"{md_path}|{tag}"`
  - 狀態常數：`READY="ready"`, `SKIPPED="skipped"`, `FAILED="failed"`
  - 新增原因代碼：`"base_missing"`（底圖檔還沒產，SKIPPED）、`"base_unknown"`（底圖 tag 不在本 MD，FAILED）、`"missing_ref:<code>"`（FAILED）、`"row_error:<detail>"`（整列錯誤：MD 讀不到、重複 tag、輸出資料夾不存在、參考圖資料夾不存在）
  - `build_jobs(rows:list[QueueRow], shared_ref_dir:str) -> tuple[list[Job], list[str]]`：回傳所有啟用列的 Job（依列序、MD 內順序），以及列層級錯誤訊息清單（`f"row {i+1}: {code}"`）。停用列與空白列忽略。
  - `find_ref(ref_dir:Path, code:str) -> Path|None`：依序找 `.png`、`.jpg`、`.webp`；**大小寫敏感**——用 `os.listdir` 精確比對檔名，不用 `Path.exists`
  - 圖片順序：底圖 `out_dir/<base>.png` 第一，接著照 cast 順序
  - 輸出路徑 helper：`output_path(job) -> Path` = `out_dir / f"{tag}.png"`

- [ ] **Step 1: 失敗測試**（用 `tmp_path` 建 MD、ref 資料夾、out 資料夾）
  ```python
  def test_ready_job_with_refs_in_order(): # cast ["lido base","tirana dressed"] 兩張圖都在 → images == [ref/"lido base.png", ref/"tirana dressed.jpg"]
  def test_ref_lookup_is_case_sensitive(): # 只有 "Tirana dressed.png" → FAILED, reason "missing_ref:tirana dressed"
  def test_base_first_when_exists(): # base 檔存在 → images[0] == out/"cg ch04_03.png"
  def test_base_missing_is_skipped(): # base tag 在 MD 裡但檔案不在 → SKIPPED "base_missing"
  def test_base_unknown_failed(): # base tag 不在 MD → FAILED "base_unknown"
  def test_md_skip_reasons_propagate(): # processed/pending_review/empty_prompt/cast_tbd → SKIPPED 同代碼
  def test_disabled_row_ignored(): ...
  def test_row_ref_dir_overrides_shared(): ...
  def test_missing_md_file_marks_row_error(): # 第 1 列 MD 不存在、第 2 列正常 → errors 有 "row 1: row_error:md_missing"，第 2 列 jobs 照出
  def test_duplicate_tag_row_error(): # → "row 1: row_error:duplicate_tag"，該列無 job
  def test_missing_out_dir_row_error(): ...  # "row_error:out_missing"
  def test_cast_none_no_images(): ...
  ```
- [ ] **Step 2:** 跑 → FAIL
- [ ] **Step 3:** 實作
- [ ] **Step 4:** 跑 → PASS

---

### Task 3: 設定檔、限制時間解析、存圖、log、SQLite（小型純模組）

**Files:** Create `src/profiles.py`, `src/limits.py`, `src/imaging.py`, `src/logger.py`, `src/store.py` 與對應 `tests/test_profiles.py`, `tests/test_limits.py`, `tests/test_imaging.py`, `tests/test_store.py`

**Interfaces:**
- `profiles.py`
  - `@dataclass class Profile: rows:list[QueueRow]（長度固定 10，不足補空列）; shared_ref_dir:str=""; tabs:int=2; delay_min:int=30; delay_max:int=90; limit_wait_min:int=60; job_timeout_min:int=10; followup_text:str="請直接生成圖片，不要提問。"`
  - `PROFILES_DIR`（專案根 `profiles/`）、`list_profiles(dir) -> list[str]`、`load_profile(dir, name) -> Profile`、`save_profile(dir, name, p) -> None`（原子寫入、UTF-8、`ensure_ascii=False`）、`delete_profile(dir, name)`、`get_last(dir) -> str|None`、`set_last(dir, name)`（存 `profiles/_last.json`，`list_profiles` 排除它）
  - 讀取時數值夾到合法範圍：tabs 1～6、delay_min≥5、delay_max≥delay_min、limit_wait_min≥1、job_timeout_min≥2；未知欄位忽略；檔案壞掉 → 回預設 `Profile()` 並不覆寫原檔
  - 名稱不可含 `\/:*?"<>|`，否則 `ValueError`
- `limits.py`：`parse_reset_time(text:str, now:datetime) -> datetime|None`。支援：英文 `in 2 hours`、`in 45 minutes`、`in 1 hour and 5 minutes`、`after 3:45 PM`／`at 3:45 PM`／`until 15:45`；中文 `2 小時後`、`45 分鐘後`、`下午3:45`、`15:45 之後`。時刻早於 now → 視為隔天。抓不到 → `None`
- `imaging.py`：`save_png(data:bytes, dest:Path) -> None`：PNG magic 直接寫；否則 Pillow 開啟轉 PNG（RGBA/RGB 保留）；寫暫存檔再 `os.replace`（覆蓋舊檔）；無法解碼 raise `ValueError`
- `logger.py`：照 `windows-tool-templates.md`「執行紀錄範本」Python 版：`write_log(msg, level="INFO")`、`write_header(task)`、`format_elapsed(seconds) -> str`（`"1m 54s"`）、`_find_project_root()`
- `store.py`：`Store(path)`，表 `jobs(key TEXT PRIMARY KEY, md_path, tag, status, conversation_url, started, updated)`；`mark_running(key, md_path, tag)`、`set_conversation(key, url)`、`clear(key)`、`stale() -> list[str]`（啟動時殘留的 running）、`clear_all_running()`；`RunLock`（複製 Civit `state.py` 的 `RunLock`，lock 檔 `runtime/run.lock`）

- [ ] **Step 1: 失敗測試**
  ```python
  # profiles
  def test_roundtrip_and_last(tmp_path): ...
  def test_rows_padded_to_ten(tmp_path): ...
  def test_values_clamped(tmp_path): # tabs 9 → 6, delay_max < delay_min → delay_max = delay_min
  def test_corrupt_profile_returns_default_and_keeps_file(tmp_path): ...
  def test_invalid_name_rejected(): with pytest.raises(ValueError): save_profile(d, "a/b", Profile())
  # limits (now = datetime(2026,10,19,14,0))
  @pytest.mark.parametrize("text,expected", [
    ("You've hit the limit. Try again in 2 hours.", datetime(2026,10,19,16,0)),
    ("try again in 1 hour and 5 minutes", datetime(2026,10,19,15,5)),
    ("You can create more images after 3:45 PM", datetime(2026,10,19,15,45)),
    ("until 13:30", datetime(2026,10,20,13,30)),
    ("請在 45 分鐘後再試", datetime(2026,10,19,14,45)),
    ("下午3:45 之後可以再產生", datetime(2026,10,19,15,45)),
    ("limit reached", None)])
  def test_parse_reset_time(text, expected): ...
  # imaging
  def test_png_written_as_is(tmp_path): ...
  def test_webp_converted_to_png(tmp_path): # Pillow 產 webp bytes → 存檔後開檔 format == "PNG"
  def test_overwrites_existing(tmp_path): ...
  def test_garbage_raises(tmp_path): with pytest.raises(ValueError): save_png(b"xx", p)
  # store
  def test_running_then_stale_after_reopen(tmp_path): ...
  ```
- [ ] **Step 2:** 跑 → FAIL
- [ ] **Step 3:** 實作（`logger.py` 開工前讀 `windows-tool-templates.md` 的執行紀錄範本照抄）
- [ ] **Step 4:** 跑 → PASS

---

### Task 4: 排程狀態機（`src/scheduler.py`）

**Files:** Create `src/scheduler.py`, `tests/test_scheduler.py`

**Interfaces:**
- Consumes: Task 2 `Job`, `READY`
- Produces:
  ```python
  class Scheduler:
      def __init__(self, tabs:int, delay_min:float, delay_max:float, limit_wait_min:float, rng:random.Random|None=None): ...
      running: set[str]          # job.key
      failed_this_run: dict[str,str]   # key -> reason
      paused: bool               # 使用者暫停
      limit_until: float|None    # epoch 秒
      def next_job(self, jobs:list[Job], now:float) -> Job|None   # 可派才回傳：未 paused、未在 limit、running 數 < tabs、now >= next_send_at；挑第一個 READY 且不在 running、不在 failed_this_run 的
      def on_sent(self, key:str, now:float) -> None               # 設 next_send_at = now + uniform(delay_min, delay_max)
      def on_started(self, key:str) -> None                       # 加入 running（派出時呼叫，在送出成功前就佔位）
      def on_finished(self, key:str) -> None                      # 移出 running
      def on_failed(self, key:str, reason:str) -> None            # 移出 running、記入 failed_this_run
      def on_limit(self, key:str, now:float, reset_at:float|None) -> None  # 移出 running（不記失敗）；limit_until = reset_at+120 或 now+limit_wait_min*60
      def resume_now(self) -> None                                # limit_until=None
      def is_idle(self, jobs:list[Job]) -> bool                   # running 空，且沒有 READY 且非失敗的 job → 一輪結束
  ```
  `now` 一律由呼叫端傳入；`limit_until` 過了自動視為恢復（`next_job` 內判斷並清空）。

- [ ] **Step 1: 失敗測試**（`rng=random.Random(0)`，或 delay_min==delay_max 讓間隔可預期）
  ```python
  def test_picks_first_ready_in_row_order(): ...
  def test_respects_tab_limit(): # tabs=2，兩個 on_started 後 next_job → None
  def test_global_send_delay(): # on_sent(k, 100) delay 30 → next_job(now=129) None, now=130 有
  def test_failed_not_redispatched_this_run(): ...
  def test_limit_pauses_dispatch_but_keeps_inflight(): # 2 running，其一 on_limit → running 剩 1、next_job None 直到 limit_until；被 limit 的 key 不在 failed_this_run，恢復後會再被挑到
  def test_limit_default_wait_and_reset_buffer(): # reset_at None → now+3600；reset_at=X → X+120
  def test_resume_now_clears_limit(): ...
  def test_paused_blocks_dispatch(): ...
  def test_idle_when_only_skipped_or_failed_left(): ...
  def test_base_unlock_after_rebuild(): # 第一次 jobs 中差分為 SKIPPED，重新建 jobs 後變 READY → 下一次 next_job 挑到它
  ```
- [ ] **Step 2:** FAIL → **Step 3:** 實作 → **Step 4:** PASS

---

### Task 5: 本機橋接（`src/bridge.py`）

**Files:** Create `src/bridge.py`, `tests/test_bridge.py`

**Interfaces:**
- 改寫自 Civit `civit_helper/bridge.py`，差異：
  - `PORT = 43191`；標頭 `X-GIP-Token`、`X-GIP-Origin`；`ensure_extension_config(root:Path)` 寫 `extension/local-config.json`
  - pairing 檔 `runtime/extension-pair.json`；`ROOT`/`RUNTIME` 從 `logger._find_project_root()` 推
  - `/result` 大小上限改 `60_000_000`（圖片 base64）
  - 新增 `last_seen` 時間戳（任何通過驗證的請求更新）、`connected(within_sec=10) -> bool`，給 GUI 顯示連線燈
  - `BridgeError` 保留 `.code`；錯誤訊息中文、不含網址
  - `command(op:str, timeout:float=90, **args) -> Any`
- [ ] **Step 1:** 失敗測試：把 Civit `tests/test_bridge.py` 五個測試改成 pytest＋新標頭；加 `test_large_result_accepted`（3 MB 字串 result 能收）、`test_connected_flag`（poll 一次後 `connected()` True）、`test_error_result_raises_with_code`（`ok:false, code:"LIMIT"` → `BridgeError.code == "LIMIT"`）
- [ ] **Step 2:** FAIL → **Step 3:** 實作 → **Step 4:** PASS

---

### Task 6: 擴充功能（`extension/`）＋ ChatGPT DOM 實測

**Files:** Create `extension/manifest.json`, `extension/worker.js`, `extension/chatgpt.js`, `extension/popup.html`, `extension/popup.js`

**協定（Python → 擴充功能指令，全部短指令，worker 一次處理一個）：**

| op | 參數 | 回傳 |
|---|---|---|
| `ping` | — | `{version, extensionId}` |
| `openTab` | — | `{tabId}`：工具視窗不存在就 `chrome.windows.create({state:'minimized', focused:false})`；在其中開 `https://chatgpt.com/` 新分頁，寫 marker，記入 `storage.session.ownedTabs` |
| `closeTabs` | — | `{closed:true}`：只關 ownedTabs；視窗內只剩工具分頁才關整個視窗 |
| `submit` | `tabId, prompt, images:[{name,mime,b64}]` | `{conversationUrl}`：導回 `https://chatgpt.com/`（新對話）→ 等載入 → 驗 marker（導航後重寫 marker）→ 選「建立圖片」工具 → 上傳圖片並等上傳完成 → 填 prompt → 送出 |
| `status` | `tabId` | `{state, conversationUrl, message}`，state ∈ `generating`／`image`／`text`／`refused`／`limit`／`needs_user`；`message` 只在 `limit`（上限訊息原文，供解析時間）與 `needs_user`（`login`／`challenge`／`composer_missing`）時填 |
| `followUp` | `tabId, text` | `{sent:true}` |
| `fetchImage` | `tabId` | `{mime, b64, count}`：取該對話最後一則助理回覆的第一張生成圖（`count` = 該則圖數） |

- worker 結構沿用 Civit `worker.js`：`poll()` 迴圈、`pendingResult` 暫存、alarms 每 30 秒、`onInstalled/onStartup`、popup `connect` 訊息、`expiresAt` 檢查、`fail(code, message)`；標頭與 port 依 Global Constraints
- 每個 tab 操作前驗證：tab 存在、網址在 `https://chatgpt.com/`、`sessionStorage['gip-owned']` 等於記錄的 marker，否則 `fail('WRONG_TAB')`／`fail('TAB_CLOSED')`
- `chatgpt.js` 匯出在頁面 MAIN world 執行的函式（`executeScript` 會序列化函式，**函式本體不能依賴模組閉包**，selector 常數要寫在函式內部或用 args 傳入）：`pageSubmit(args)`、`pageStatus()`、`pageFollowUp(text)`、`pageFetchImage()`。selector 與判斷文字集中在檔頭一個 `SELECTORS`／`PATTERNS` 物件，以 args 傳進頁面函式
- 上傳：base64 → `File` → `DataTransfer` → 設到 `input[type=file]` 並派發 `change`；等縮圖出現且無上傳中指示
- 取圖：在頁面內 `fetch(img.src, {credentials:'include'})` → blob → base64；host 權限依實測加上圖片網域
- `pageStatus` 判斷順序：登入頁／驗證頁 → `needs_user`；串流中（停止鈕存在）→ `generating`；最後一則助理回覆有生成圖 → `image`；符合上限 PATTERNS → `limit`；符合拒絕 PATTERNS → `refused`；回覆結束但無圖 → `text`
- popup：照 Civit `popup.js`（連線測試＋立即連接），文字改成本工具

- [ ] **Step 1:** 用 Claude in Chrome 開新分頁到 `https://chatgpt.com/`（**不送出任何訊息**），以 `read_page`／`javascript_tool` 實測並記錄：輸入框、檔案 input、送出鈕、停止鈕、「建立圖片」工具的開啟路徑（工具選單按鈕→選項）、助理訊息容器、圖片元素。結果寫進 `chatgpt.js` 的 `SELECTORS`，並在 `docs/PITFALLS.md` 記下實測日期
- [ ] **Step 2:** 寫 `manifest.json`（MV3，`permissions: ["scripting","storage","alarms"]`，`host_permissions: ["https://chatgpt.com/*","http://127.0.0.1:43191/*"]` ＋實測得到的圖片網域）、`worker.js`、`chatgpt.js`、popup
- [ ] **Step 3:** 用 `node --check extension/worker.js extension/chatgpt.js extension/popup.js` 確認語法
- [ ] **Step 4:** 在 ChatGPT 分頁以 `javascript_tool` 執行 `pageStatus` 與 `pageSubmit` 的「定位部分」（不點送出），確認每個 selector 都唯一命中；生成中／圖片／拒絕／上限的判斷**無法在無額度下驗證**，在 PITFALLS 註明待使用者實跑

---

### Task 7: Runner（`src/runner.py`）

**Files:** Create `src/runner.py`, `tests/test_runner.py`

**Interfaces:**
- Consumes: `build_jobs`, `output_path`, `Job` (T2)；`Profile` (T3)；`Scheduler` (T4)；`parse_reset_time` (T3)；`save_png` (T3)；`mark_done` (T1)；`Store` (T3)；`write_log`/`write_header` (T3)；`Bridge.command`、`BridgeError` (T5)
- Produces:
  ```python
  class Runner(threading.Thread):
      def __init__(self, profile:Profile, bridge, events:queue.Queue, store, clock=time.time, sleep=time.sleep): ...
      def pause(self) / resume(self) / stop(self) / resume_limit_now(self)
  ```
  事件（放進 `events`，GUI 消化）：`("scan", jobs, row_errors)`、`("job", key, status, reason)`（status ∈ `ready/running/done/skipped/failed`）、`("state", text_code, extra)`（`running`／`paused`／`limit_wait`（extra=恢復 epoch）／`needs_user`（extra=原因）／`finished`）、`("log", line)`

  迴圈（每 tick `sleep(2)`）：
  1. 重建 jobs（`build_jobs`），發 `scan`（只在內容變動時發）
  2. 對每個進行中的槽：距上次查詢 ≥5 秒才 `status`；依結果：
     - `image` → `fetchImage` → `save_png(output_path)` → `mark_done` → `store.clear` → `scheduler.on_finished` → job done；`count>1` 寫 WARN log
     - `text` → 該槽未補送過就 `followUp(profile.followup_text)` 並標記；補送過 → `on_failed("no_image")`
     - `refused` → `on_failed("refused")`；`limit` → `on_limit(reset=parse_reset_time(message))`，發 `limit_wait`
     - `needs_user` → 全域暫停（`scheduler.paused=True`），發 `needs_user`
     - 逾時（送出後 > `job_timeout_min`）→ `on_failed("timeout")`
     - `BridgeError` code `WRONG_TAB`/`TAB_CLOSED` → 該張 `on_failed("tab_lost")`、全域暫停發 `needs_user`；其他 BridgeError → `on_failed("error")`
  3. 若 `next_job` 有回傳：沒有空閒分頁就 `openTab`；`on_started`；`store.mark_running`；讀圖片 base64；`submit`；成功 `on_sent`、`store.set_conversation`；失敗依上面規則
  4. `stop()` 或 `is_idle` → `closeTabs`，發 `finished`，寫結束 log 行
  - 暫停：`scheduler.paused=True`，進行中照常收
  - 啟動時 `store.stale()` 非空 → 寫 log、`clear_all_running()`（MD 沒標 true 就會再跑）
  - log：開始寫 header `Run | <n> rows | tabs=<n> delay=<a>-<b>s`；每張完成 `[OK] <tag> saved, elapsed`；失敗 `[ERROR] <tag> -> <reason>`

- [ ] **Step 1: 失敗測試**：`FakeBridge`（依腳本回應 `openTab/submit/status/fetchImage/followUp/closeTabs`，記錄呼叫）、假 clock/sleep（每次 sleep 推進時間，不真的等），tmp MD＋ref＋out
  ```python
  def test_happy_path_saves_png_and_marks_done(): # status 序列 generating→image；檔案存在、MD 那段變 true、事件有 done、最後 finished
  def test_text_reply_followup_once_then_fail(): # text→(followUp)→text → failed no_image，followUp 恰一次
  def test_text_then_image_after_followup(): ...
  def test_refused_fails_without_followup(): ...
  def test_limit_waits_then_retries_same_job(): # 第一次 status limit "try again in 1 hour" → 時間推進 1h+2m 前不再 submit；之後同 tag 再 submit 並成功
  def test_needs_user_pauses_all(): ...
  def test_timeout_fails(): # 一直 generating 超過 10 分鐘
  def test_concurrency_respects_tabs(): # tabs=2、3 個 READY → 同時最多 2 個 running submit
  def test_diff_job_runs_after_base_in_same_run(): # 底圖完成後同一輪差分被 submit，且 images[0] 是底圖
  def test_stop_closes_tabs(): ...
  ```
- [ ] **Step 2:** FAIL → **Step 3:** 實作 → **Step 4:** PASS

---

### Task 8: GUI（`src/gui.py`、`src/texts.py`、`src/main.py`）

**Files:** Create `src/gui.py`, `src/texts.py`, `src/main.py`, `tests/test_texts.py`

先讀 `tkinter-ui/skeleton.py`、`INDEX.md`、`pattern_file_picker.py`、`pattern_fixed_window.py`、`pattern_status_bar.py`、`pattern_i18n.py` 最後一段。

**版面（spec §8）：**
1. 頂列：設定檔 `Combobox`＋「另存新設定檔」「刪除」；連線燈（每 2 秒查 `bridge.connected()`；未連線顯示「擴充功能未連線：請確認 Chrome 開著且已載入擴充功能」）
2. 共用參考圖資料夾（Entry＋「選擇…」用 `filedialog.askdirectory`）
3. 佇列：10 列 grid，每列：序號、啟用 Checkbutton、MD（Entry＋選擇 `askopenfilename(filetypes=[("Markdown","*.md")])`）、輸出資料夾（Entry＋選擇）、參考圖覆寫（Entry＋選擇）、↑ ↓、清除
4. 節奏：同時分頁 Spinbox 1～6、間隔最短/最長秒、上限等待分鐘、單張逾時分鐘、補送文字 Entry
5. 按鈕：「掃描」（不跑，只顯示會跑哪些）、「開始」「暫停／繼續」「停止」「立即恢復」（只在 limit_wait 啟用）
6. 狀態清單 `Treeview`（MD 檔名、tag、狀態、原因），上方摘要「可跑 N／跳過 N／失敗 N／完成 N」；固定高度可捲動（`pattern_fixed_window`）
7. log 區（`FM` 字型），與 app.log 同一呼叫（`_log()` 同時 `write_log` + 推 UI）
8. 底部 status bar：`執行中`／`暫停中`／`已達上限，預計 HH:MM 恢復`／`需要你處理：<原因>`／`已完成`

**行為：**
- 任一設定變動 → 存回目前設定檔；啟動時載入 `get_last()`，沒有就建立 `預設`
- 執行中鎖定設定區（`pattern_recursive_disable` 思路）
- `Bridge` 在 GUI 啟動時就開（連線燈才有意義），`RunLock` 在程式啟動時取得，取不到顯示「工具已經在執行」後結束
- 關窗：執行中先確認（skeleton `_on_close`），確認後 `runner.stop()`
- `texts.py`：`STATUS_TEXT`、`REASON_TEXT`（所有原因代碼 → 中文，`missing_ref:<code>` → `缺參考圖：<code>`，`row_error:*` 逐一對應），`reason_text(code) -> str`，未知代碼回原字串

- [ ] **Step 1:** 失敗測試 `tests/test_texts.py`：
  ```python
  def test_every_reason_code_has_text(): # 收集 mdspec/jobs/runner 中定義的所有原因代碼常數，每個 reason_text 都不等於原碼
  def test_missing_ref_formatted(): assert reason_text("missing_ref:lido base") == "缺參考圖：lido base"
  ```
  （為此 mdspec/jobs/runner 的原因代碼集中成 `REASONS` tuple 常數）
- [ ] **Step 2:** FAIL → **Step 3:** 實作 texts＋gui＋main → **Step 4:** test PASS；`& "$VenvPython" -c "import sys; sys.path.insert(0,'src'); import gui"` 匯入無錯
- [ ] **Step 5:** 以 `& "$VenvPython" src/main.py` 背景啟動，用螢幕截圖確認視窗出現且版面正確（不阻塞對話：背景執行，看完關閉）

---

### Task 9: 啟動器、文件、整合驗收

**Files:** Create `GPT圖片產生器啟動器.bat`, `launcher.ps1`, `README.md`, `docs/ARCHITECTURE.md`, `docs/CHANGELOG.md`, `docs/TODO.md`, `docs/PITFALLS.md`（Task 6 已建則補充）

- [ ] **Step 1:** 讀 `windows-tool-pitfalls.md`、`windows-tool-templates.md`，照 Python 版範本寫薄 BAT＋`launcher.ps1`（uv 檢查、首次安裝說明含「Pillow：圖片格式轉換」、venv 外置、`pythonw` 或 `python` 啟動 `src/main.py`、log header），PS1 補 UTF-8 BOM
- [ ] **Step 2:** `powershell -NoProfile -File launcher.ps1` 在 venv 已存在的情況下驗證能啟動到 GUI（背景執行、截圖、關閉）
- [ ] **Step 3:** README（banner、`規則檔: windows-tool.md`、類型 Windows 工具、**首次安裝擴充功能步驟**：chrome://extensions → 開發人員模式 → 載入未封裝 → 選 `extension` 資料夾；先雙擊 BAT 一次產生 `local-config.json` 再載入）、ARCHITECTURE（元件、協定表、venv 位置、測試補裝指令）、CHANGELOG、TODO（待實測項目：上傳上限、多分頁併發、上限訊息文字、生成狀態判斷）、PITFALLS
- [ ] **Step 4:** 全部測試 `& "$VenvPython" -m pytest -v` 全綠
- [ ] **Step 5:** 整合煙霧測試（需使用者 Chrome 已載入擴充功能時才做；否則列入交付說明）：GUI 連線燈綠、「掃描」對真實 `cg.md` 列出正確可跑數
