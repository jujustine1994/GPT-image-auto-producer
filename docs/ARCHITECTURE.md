# ARCHITECTURE — GPT 圖片產生器

## 總覽（含現狀）

讀多份生圖需求 MD，透過裝在使用者日常 Chrome 的 MV3 擴充功能，在 ChatGPT（對話模式；2026-10-20 起不再選「製作圖像」工具）逐張產圖、存成 `<tag>.png`、寫回 `已處理：true`。設計文件：`docs/superpowers/specs/2026-10-19-gpt-image-auto-producer-design.md`。

**已完成功能：**
- MD 解析（認 prompt 圍欄、分級標記、全形冒號欄位、出場人物代碼）與「已處理」單行寫回（保留 BOM、CRLF/LF）
- 多檔案佇列（最多 10 組 MD＋輸出資料夾＋選填參考圖資料夾），由上往下跑；專案設定檔存檔／切換
- 參考圖（大小寫敏感）與底圖（差分）上傳，順序：底圖 → 出場人物
- 節奏：同時分頁數、全域隨機送出間隔、額度上限自動等待（解析恢復時間）、單張逾時
- 產圖速率限制：ChatGPT 是用助理文字回覆（「目前因圖片生成速率限制…需要等待約 3 分鐘」），不是橫幅；status 先比對 `limitPatterns` 再判斷 text，解析出等待時間＋120 秒緩衝後自動續跑
- 只回文字時補送一次固定文字，仍沒圖則標失敗；被拒直接標失敗；連續 3 張失敗自動暫停（R18 被擋不算：回覆含「色情」「性」「裸露」即標 `refused_r18`，計數歸零）
- 失敗清單：每個輸出資料夾的 `_失敗清單.md`（`src/failures.py`），同一 MD＋tag 只留最新一列，含 ChatGPT 回覆節錄（status 回傳的 `reply`）；成功產出後移除，全部成功就刪檔。MD 不寫失敗原因
- 節奏設定沒有上限（`profiles.normalize` 只擋分頁 < 1、負數間隔、最長 < 最短），GUI 讀值也走同一個函式
- 需要使用者處理（登出、驗證、找不到元素、分頁被關、寫檔失敗）時全部暫停並說明
- tkinter 單一視窗：設定、掃描（預覽）、開始（＝掃描＋開始）／暫停／停止／立即恢復、狀態清單＋執行紀錄並排、連線燈；視窗依螢幕大小開（支援 200% 縮放）
- 存圖：頁面內 `fetch(blob:)` 取原始檔，PNG 原樣寫入；實測與 ChatGPT 下載鈕存的檔案 SHA256 相同
- 無黑窗啟動：VBS → `launcher.ps1 -Silent` → pythonw；錯誤彈窗，traceback 在 `logs\last_error.txt`
- 自動開 Chrome：工具啟動 1.5 秒後、按開始時，擴充功能沒連上且 Chrome 沒在跑就開 Chrome（縮小、不搶焦點；用 `runtime/extension-pair.json` 的擴充功能 ID 找出裝了它的設定檔，帶 `--profile-directory`；不開遠端除錯）；Chrome 已開就等 alarm 喚醒，不另開視窗。按開始時最多等 45 秒，連上自動開始
- 工具視窗縮小：擴充功能端無效，由 `chrome.ToolWindows`（Win32）負責；runner 開始前先 `closeTabs` 收掉上次殘留的工具視窗
- icon：擴充功能 `extension/icons/`（16/32/48/128）、工具視窗 `src/app_icon.ico`，工作列用 AppUserModelID `CTH.GPTImageProducer`

**實機驗收（2026-10-20）：** 擴充功能＋最小化視窗跑通 2 張（不帶參考圖 36 秒、帶 1 張參考圖 1 分 17 秒），PNG 存檔與 MD 寫回都正確

**尚未完成：** 見 docs/TODO.md

## 目錄結構

```
root/
  README.md
  GPT圖片產生器啟動器.vbs   ← 唯一入口
  launcher.ps1              ← uv / venv 檢查與啟動（UTF-8 BOM）
  requirements.txt          ← Pillow
  requirements_test.txt     ← pytest
  src/
    main.py       ← 入口：banner → 執行鎖 → 本機橋接 → GUI
    gui.py        ← tkinter 視窗
    runner.py     ← 背景執行緒：派工作、查狀態、收圖、寫回
    scheduler.py  ← 排程狀態機（純邏輯）
    jobs.py       ← 佇列列 → Job（參考圖、底圖、跳過/失敗原因）
    mdspec.py     ← MD 解析與寫回
    bridge.py     ← 本機 HTTP 橋接（/poll、/result）
    profiles.py   ← 專案設定檔
    limits.py     ← 上限訊息 → 恢復時間
    imaging.py    ← 存 PNG（非 PNG 先轉檔）
    chrome.py     ← 找 chrome.exe、挑設定檔、必要時開 Chrome；ToolWindows 用 Win32 縮小工具視窗
    failures.py   ← 輸出資料夾的 _失敗清單.md
    app_icon.ico/png ← 工具視窗 icon
    store.py      ← SQLite 進行中紀錄、單一執行鎖
    fsutil.py     ← 暫存檔＋替換（檔案被鎖時重試）
    logger.py     ← logs/app.log
    texts.py      ← 介面中文（代碼 → 顯示文字）
  extension/
    manifest.json
    worker.js     ← service worker：輪詢本機、管理分頁、submit 流程
    chatgpt.js    ← 頁面操作與所有 ChatGPT 元素定位（改版只改這裡）
    popup.html/js ← 連線診斷
    icons/        ← 擴充功能 icon（16/32/48/128）
  tests/          ← pytest
  test_run/       ← 實機測試包：test.md（2 段）、refs/（參考圖）、out/（輸出，gitignore）
  docs/
  profiles/       ← 專案設定檔（gitignore）
  runtime/        ← state.db、run.lock、extension-pair.json（gitignore）
  logs/           ← app.log（gitignore）
```

## 檔案職責

| 檔案 | 職責 |
|------|------|
| `src/runner.py` | 每 2 秒一個 tick：查進行中分頁狀態 → 重新掃描 MD → 派下一張；處理 image/text/refused/limit/needs_user |
| `src/scheduler.py` | 決定能不能派、派哪張（running 上限、送出間隔、上限等待、本輪完成/失敗集合） |
| `src/jobs.py` | 判定每段 ready/skipped/failed 與原因，組出要上傳的圖片清單 |
| `extension/worker.js` | 每個工具分頁一個最小化視窗、sessionStorage marker 驗證歸屬、submit 步驟的等待迴圈 |
| `extension/chatgpt.js` | `pageCommand(cfg, action, args)`：probe / clickChatMode / openToolMenu / clickImageTool / upload / insertPrompt / send / status / fetchImage |

## 執行流程

```
按開始 → Runner.tick
  → build_jobs（掃 MD）→ Scheduler.next_job
  → bridge: openTab → submit（新對話→切「對話」→上傳→貼 prompt→送出）
  → 每 5 秒 status（image / text / refused / limit 都要連續兩次相同才採用；generating 就繼續等，直到單張逾時）
  → image: fetchImage → save_png → mark_done
  → text: followUp 一次；limit: 等待；needs_user: 暫停
  → 全部沒得跑 → closeTabs → 結束
```

送出前失敗（submit 拋錯）會關掉該分頁的視窗，下一張或按「繼續」時再開新的；成功的分頁會留著給下一張重用。

### 擴充功能指令協定

| op | 參數 | 回傳 / 錯誤碼 |
|---|---|---|
| ping | — | {version, extensionId} |
| openTab | — | {tabId} |
| closeTab / closeTabs | tabId / — | {closed} |
| submit | tabId, prompt, images[{name,mime,b64}] | {turnCount}；錯誤 LIMIT / NEEDS_USER(原因) / UPLOAD_FAILED / TAB_CLOSED / WRONG_TAB / EXPIRED |
| followUp | tabId, text | {turnCount} |
| status | tabId, afterTurn | {state: generating/image/text/refused/limit/needs_user, url, message} |
| fetchImage | tabId | {mime, b64, count} |

## 關鍵設定變數

| 變數 | 預設值 | 說明 |
|------|--------|------|
| `bridge.PORT` | `43191` | 本機橋接 port（Civit Helper 用 43187，可同時裝） |
| `runner.TICK` | `2` 秒 | 主迴圈間隔 |
| `runner.STATUS_EVERY` | `5` 秒 | 每個分頁查狀態間隔 |
| `runner.TIMEOUTS` | submit 240s、status 20s… | 各指令逾時 |
| Profile 預設 | 分頁 2、間隔 30–90s、上限等待 60 分、逾時 10 分 | GUI 可改，無上限 |

### venv 與測試

- venv：`%USERPROFILE%\venvs\GPT image auto producer\`（不放專案內，避免 Google Drive 同步弄壞）
- 補裝測試套件：`uv pip install -r requirements_test.txt --python "$env:USERPROFILE\venvs\GPT image auto producer\Scripts\python.exe"`
- 跑測試：`& "$env:USERPROFILE\venvs\GPT image auto producer\Scripts\python.exe" -m pytest tests -q`
