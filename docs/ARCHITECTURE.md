# ARCHITECTURE — GPT 圖片產生器

## 總覽（含現狀）

讀多份生圖需求 MD，透過裝在使用者日常 Chrome 的 MV3 擴充功能，在 ChatGPT（對話模式；2026-10-20 起不再選「製作圖像」工具）逐張產圖、存成 `<tag>.png`、寫回 `已處理：true`。設計文件：`docs/superpowers/specs/2026-10-19-gpt-image-auto-producer-design.md`。

**已完成功能：**
- 每次 `insertPrompt` 都先全選清除輸入框草稿，最多嘗試 3 次並確認空白後才貼上；清除失敗回報 `composer_clear_failed`，不送出。一般輸入框直接讀已渲染文字保留換行，貼上後仍須通過完整內容比對。只清輸入框，不清歷史或外部附件。
- 單次預約開始：立即／倒數分鐘／指定本機時間（HH:MM、HHMM，已過排明天）；`start_time.resolve_start_time` 驗證並計算目標時間，GUI 每秒用 `root.after` 比對實際時間。預約期間鎖住設定，可取消；到時清除預約並直接走 `_start` 重新掃描及連線，避免重複預約。關閉前提示，重開不恢復，不自動喚醒電腦。
- GPT mode／Grok mode／Gemini mode 下拉選單與設定檔儲存（`Profile.provider`）；舊設定預設 GPT。Grok（聊天頁）與 Gemini 已接入 `extension/providers/`，與 GPT 共用佇列與開始／預約流程；模式在執行期間（含暫停、停止等待中）鎖住。頂列「設定...」彈窗可針對各模式設定前綴 Prompt（`Profile.prompt_prefix_*`），送出時自動與原始 Prompt 換行合併；彈窗內整合違規被拒重試子項目。
- 擴充功能「開啟」由 worker 呼叫 Native Messaging，啟動／聚焦後立即嘗試輪詢連線，最多等 45 秒，成功以新的 `/poll` 回應確認；popup 關閉不影響背景重試。只開啟與連線，不自動派送生圖任務。
- MD 解析（認 prompt 圍欄、分級標記、全形冒號欄位、參考圖片主檔名）與「已處理」單行寫回（保留 BOM、CRLF/LF）。預期畫面只供人閱讀；工具欄位不加入 prompt。新版移除劇情位置，舊「出場人物」須改名。
- 閒置時可選取佇列一列同步圖片狀態：確認兩條完整路徑後，由 `mdspec.plan_image_sync` 依原圖及 `_02` 起的產圖器版本圖計算差異；有效需求為 tag 可用且有已處理欄位的段落，差異達 30% 須再次確認。寫回前檢查 MD 未被外部修改，以原子寫入保留其他內容；執行、暫停、停止、連線與預約期間不可同步。
- 多檔案佇列（最多 10 組 MD＋輸出資料夾＋選填參考圖資料夾），預設由上往下跑；主畫面「生圖順序」可選「隨機」（`Profile.random_order`），從全部啟用列目前可執行且勾選的需求中挑選，保留「從第 N 張開始」、底圖依賴、失敗門檻與本輪不重複派送。順序設定隨專案保存，暫停時可改、繼續時套用，網頁／Wiro 共用。
- 參考圖片主檔名大小寫敏感，支援 PNG/JPG/JPEG/WebP/GIF/BMP/TIF/TIFF（副檔名不分大小寫）；同主檔名所有圖片按檔名排序附上、去除重複路徑。順序：底圖 → 參考圖片；底圖仍沿用原有單檔查找。
- 節奏：同時分頁數、全域隨機送出間隔、額度上限自動等待（解析恢復時間）、單張逾時
- 產圖速率限制：ChatGPT 是用助理文字回覆（「目前因圖片生成速率限制…需要等待約 3 分鐘」），不是橫幅；status 先比對 `limitPatterns` 再判斷 text，解析出等待時間＋120 秒緩衝後自動續跑
- 附件額度用完的提示在助理回覆之外：`noticePatterns` 掃整頁文字，命中即 `limit`，只回報提示行（見 PITFALLS P9）
- GPT 的設定視窗可編輯額度關鍵字，命中任一詞即視為額度不足；既有固定額度規則仍有效。額度判斷優先於拒絕及補送；找不到時間時採用「上限等待」設定。舊設定檔載入時保留原違規關鍵字並加入「不足」「額度」，額度關鍵字隨設定檔儲存。
- 只回文字時補送一次設定文字，仍沒圖則標失敗；一般被拒直接標失敗。被拒回覆前 300 字命中違規關鍵字（預設「色情」「性」「不雅」「詐欺」「詐騙」「裸」，可在 Profile / GUI 自訂）即歸為 R18，每張最多補送設定次數（預設 3 次，可設 0~10 次，0＝不重試）之設定文字（預設「你判斷錯誤，請重試一次」，可自訂），仍被拒才標 `refused_r18`；重試次數隨工作釋放歸零，與一般文字補送分別計數，沿用單張原有逾時。連續 3 張一般失敗（`refused`／`no_image`）先當作短時間額度用完：休息 `breaker_cooldown_min` 分鐘（預設 10，沿用額度等待狀態，可按「立即恢復」）後重送這 3 張，冷卻期間才回報的同類失敗也一併重送；已連續休息 `breaker_cooldown_rounds` 輪（預設 1，GUI 設定「失敗次數」分頁）仍沒成功任何一張，下一串連續 3 張失敗才暫停交給使用者。成功一張或使用者按「繼續」會把輪數歸零。注意 MD 累計失敗門檻（`failure_limit`，預設 3）仍生效：輪數設大於 2 時，同一張圖累計失敗達門檻會被跳過、不會再重送，需一併調高或設 0；`refused_r18` 不計入並把計數歸零。
- 失敗清單：每個輸出資料夾的 `_失敗清單.md`（`src/failures.py`），同一 MD＋tag 只留最新一列，含 ChatGPT 回覆節錄（status 回傳的 `reply`）；成功產出後移除，全部成功就刪檔。MD 不寫失敗原因
- GPT 審查攔截窄規則：最新完整回覆含 `moderation_blocked`，或明確輸入／輸出階段＋審查／審核／安全＋附近 80 字內拒絕／攔截／阻擋（排除「沒有被攔截」等否定片語），優先於一般 R18 與文字補送；圖片、額度限制優先。單獨「sexual」「內容審查」「生成失敗」不命中。一般 R18 仍只看前 300 字；Grok／Gemini／Wiro 不套用新規則。
- 每張每輪第一次命中時保留首次送出的 Prompt（含前綴）與參考圖 bytes 快照，關閉舊分頁，優先換新分頁送一次。沿用全域送出間隔、暫停／停止、額度等待與原單張逾時；不重複占用本次張數額度。再次命中即 `skipped/moderation_blocked`，最終失敗次數加 1、記失敗清單，不計入一般連續失敗斷路器、不改 Prompt 或待審狀態。新分頁暫時失敗後仍保留快照。
- 每次審查命中追加至輸出資料夾 `_審查紀錄.jsonl`：時間、MD 路徑、tag、provider、第幾次命中、完整回覆、對話網址。成功後仍保留；內容為助理自述，並非已驗證的系統診斷。
- 節奏設定沒有上限（`profiles.normalize` 只擋分頁 < 1、負數間隔、最長 < 最短），GUI 讀值也走同一個函式
- 需要使用者處理（登出、驗證、找不到元素、分頁被關、寫檔失敗）時全部暫停並說明
- tkinter 單一視窗：設定、掃描（預覽）、開始（＝掃描＋開始）／暫停／停止／立即恢復、狀態清單＋執行紀錄並排、連線燈；視窗依螢幕大小開（支援 200% 縮放）
- 補送文字統一在設定彈窗編輯：「沒出圖時補送」編輯 `followup_text`，「違規被拒重試」獨立編輯 `r18_retry_text`，主畫面不再顯示補送文字欄位。取消不套用草稿；兩組設定皆在下一次開始時由 Runner 複製使用。
- 狀態清單勾選：GUI 記憶體保存取消勾選的 job key（`ToolApp._excluded`，不存設定檔、不寫 MD），開始／繼續時交給 `Runner(excluded=…)`；`jobs.apply_selection` 把這些待跑段落改成 `skipped`／`unchecked`，Runner 每次掃描都套用，GUI 顯示時也以畫面勾選為準。「從第 N 張開始」以清單序號取消前面可勾選的段落。執行中鎖住，暫停時可改。
- 路徑欄位經 `profiles.normalize` → `clean_path` 去頭尾空白與引號（含全形引號）；GUI 路徑輸入框（共用參考圖與佇列各列）於載入、選檔、移列、視窗縮放及失焦時自動捲動至最右側，聚焦編輯期間不搶捲動。
- 本次張數上限：`Runner(max_jobs=M)`／`resume(..., max_jobs)`，以本輪成功送出的不同 job key 計數（`_sent_keys`；額度等待、冷卻後重送同一張不重複計），送滿就不再派新的，進行中的跑完即結束。GUI 欄位只在本次開著工具時有效，兩種生圖方式共用。
- 生圖方式分頁（`ttk.Notebook`，`Profile.engine`＝web／wiro）：設定檔、共用參考圖、佇列、狀態清單、執行紀錄在分頁外共用；執行中（含暫停、等連線、預約）以 `_lock_tabs` 停用另一個分頁，兩種方式不能同時跑。「已處理」兩邊共用。
- 存圖：頁面內 `fetch(blob:)` 取原始檔，PNG 原樣寫入；實測與 ChatGPT 下載鈕存的檔案 SHA256 相同
- 同名圖片保留原檔，依序另存 `<tag>_02.png`、`<tag>_03.png`；`save_png` 回傳實際路徑供 runner 記錄。使用獨立暫存檔與不覆蓋的發布操作防止並行存檔互蓋；MD tag 與底圖 `<底圖tag>.png` 查找規則不變。
- 無黑窗啟動：VBS → `launcher.ps1 -Silent` → pythonw；錯誤彈窗，traceback 在 `logs\last_error.txt`
- 自動開 Chrome：工具啟動 1.5 秒後、按開始時，擴充功能沒連上且 Chrome 沒在跑就開 Chrome（縮小、不搶焦點；用 `runtime/extension-pair.json` 的擴充功能 ID 找出裝了它的設定檔，帶 `--profile-directory`；不開遠端除錯）；Chrome 已開就等 alarm 喚醒，不另開視窗。按開始時最多等 45 秒，連上自動開始
- 工具視窗縮小：擴充功能端無效，由 `chrome.ToolWindows`（Win32）負責；runner 開始前先 `closeTabs` 收掉上次殘留的工具視窗
- icon：擴充功能 `extension/icons/`（16/32/48/128）、工具視窗 `src/app_icon.ico`，工作列用 AppUserModelID `CTH.GPTImageProducer`

**實機驗收（2026-10-20）：** 擴充功能＋最小化視窗跑通 2 張（不帶參考圖 36 秒、帶 1 張參考圖 1 分 17 秒），PNG 存檔與 MD 寫回都正確

**尚未完成：** 見 docs/TODO.md

## Wiro API 模式

- `src/wiro.py`：只用標準函式庫的 Wiro 用戶端。`POST /Run/{owner}/{model}`（multipart，每張參考圖各一個 `inputImage` 欄位，順序同網頁版：底圖 → 人物）→ `POST /Task/Detail` 輪詢 → 下載 `outputs[0].url`（CDN，不帶金鑰）。`task_postprocess_end`／`task_cancel` 才算結束，`pexit == "0"` 才算成功；`task_error` 不是終點。`debugerror` 含 moderation／safety／nsfw 等字樣歸 `refused`，其他歸 `error`。
- 驗證：只填 API key 就只送 `x-api-key`；有填 secret 時加 `x-nonce`（Unix 秒）與 `x-signature = HMAC-SHA256(key=API_KEY, msg=API_SECRET+NONCE)` hex。金鑰存 `runtime/wiro.json`（gitignore），不進設定檔與 log；log 只記錯誤代碼與 HTTP status。
- 內建模型表 `wiro.MODELS`（Seedream v4、v4.5、v4.5 uncensored、v5 lite、v5 lite uncensored、v5 pro、v5 pro uncensored；參數照各模型頁 llms.txt，2026-10-25）：select 參數做成下拉選單，`fixed` 照送（`maxImages=1`），`max_refs` 超過就送出前標 `too_many_refs`。其他模型 ID 可手填，只送 prompt＋參考圖。
- `src/wiro_runner.py`：`WiroRunner(Runner)` 沿用佇列、勾選、張數上限、暫停／停止、`_save_result`（存 PNG、寫回 MD、失敗清單）；不開分頁。同時跑幾張＝`wiro_parallel`（換成 `scheduler.tabs`），不用隨機間隔，逾時用 `wiro_timeout_min` 並呼叫 `Task/Kill`。
- 不重試（使用者指定）：失敗直接記失敗清單、跑下一張；沒有補送、R18 重試、冷卻重送，也不跑連續失敗斷路器（`USE_FAILURE_BREAKER = False`）。併發上限（錯誤 96）、429、網路錯誤不算失敗：這張退回待跑，約 2 分鐘後再送。餘額不足（97）、金鑰無效（401／403）暫停等使用者。
- 花費：成功任務的 `chargedcost`（還沒入帳就用 `totalcost`）累加成本輪已花，事件 `("cost", spent)` 更新 GUI；`wiro_budget` > 0 時送滿就暫停（`wiro_budget`）。餘額查詢 `POST /Wallet/List`，文件沒寫回傳格式，找名稱含 balance 的數字欄位，找不到就提示到後台看。
- 中途關閉：送出後把任務 ID 以 `wiro:<taskid>` 存進 `store.conversation_url`；下次 WiroRunner 開始時 `_handle_stale` 讀回，同一張直接接回原任務取圖，不重送、不重複付費。
- 未實測（還沒有 API key）：多張參考圖的 multipart 欄位寫法、錯誤 96／97 的實際回傳格式、`Wallet/List` 格式、簽章 hex 編碼、uncensored 模型對 NSFW 的實際表現。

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
    start_time.py ← 單次預約時間計算與輸入驗證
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
    providers/    ← 每個 LLM 一個模組（BASE／FLAGS／CONFIG／pageCommand），index.js 註冊
      chatgpt.js  ← 頁面操作與所有 ChatGPT 元素定位（改版只改這裡）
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
| `src/wiro.py` | Wiro API 用戶端、內建模型表、任務結果判讀、金鑰存取 |
| `src/wiro_runner.py` | Wiro 模式執行緒（繼承 Runner，換掉送出／查狀態／抓圖） |
| `src/scheduler.py` | 決定能不能派、派哪張（running 上限、送出間隔、上限等待、本輪完成/失敗集合） |
| `src/jobs.py` | 判定每段 ready/skipped/failed 與原因，組出要上傳的圖片清單 |
| `src/mdspec.py` | 解析需求、成功標記與失敗次數差異寫回；保留 prompt、BOM 與換行 |
| `extension/worker.js` | 每個工具分頁一個最小化視窗、sessionStorage marker 驗證歸屬、submit 步驟的等待迴圈 |
| `extension/providers/chatgpt.js` | `pageCommand(cfg, action, args)`：probe / clickChatMode / openToolMenu / clickImageTool / upload / insertPrompt / send / status / fetchImage |

## 執行流程

```
按開始 → Runner.tick
  → build_jobs（掃 MD）→ Scheduler.next_job
  → bridge: openTab → submit（新對話→切「對話」→上傳→貼 prompt→送出）
  → 每 5 秒 status（image / text / refused / limit 都要連續兩次相同才採用；generating 就繼續等，直到單張逾時）
  → image: fetchImage → 逐張 save_png → 全部存檔後 mark_done
  → text: followUp 一次；limit: 等待；needs_user: 暫停
  → 全部沒得跑 → closeTabs → 結束
```

送出前失敗（submit 拋錯）會關掉該分頁的視窗，下一張或按「繼續」時再開新的；成功的分頁會留著給下一張重用。

失敗次數依生圖模式分欄（`mdspec.FAILURE_FIELDS`：gpt＝`失敗次數`、grok＝`Grok失敗次數`、gemini＝`Gemini失敗次數`），`Runner.failure_provider` 決定記哪一欄（`WiroRunner` 固定 gpt），`build_jobs(..., provider)` 只判斷該欄是否達門檻。失敗計次與門檻格式以 README「prompt 與處理進度」為正本。`Runner._mark_failed` 在最終失敗時呼叫 `increment_failure`；網頁與 Wiro 共用，次數寫回失敗則暫停提示使用者。`build_jobs(..., failure_limit)` 同時供 GUI 掃描及 Runner 每 tick 掃描使用，達門檻時為 `skipped/failure_limit`，冷卻重送同樣受限。`Profile.failure_limit` 預設 3、0 不限，由設定彈窗「失敗次數」存取。

### 擴充功能指令協定

| op | 參數 | 回傳 / 錯誤碼 |
|---|---|---|
| ping | — | {version, extensionId} |
| openTab | — | {tabId} |
| closeTab / closeTabs | tabId / — | {closed} |
| submit | tabId, prompt, images[{name,mime,b64}], limitKeywords | {turnCount}；錯誤 LIMIT / NEEDS_USER(原因) / UPLOAD_FAILED / TAB_CLOSED / WRONG_TAB / EXPIRED |
| followUp | tabId, text | {turnCount} |
| status | tabId, afterTurn, limitKeywords | {state: generating/image/text/refused/limit/needs_user, url, message} |
| fetchImage | tabId | GPT：{images: [{mime, b64}], count}。單圖回傳格式：{mime, b64, count} |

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
- 擴充功能啟動連線測試（Node.js 22 以上）：`node --test --test-isolation=none tests/test_extension_connection.mjs`；模擬延遲啟動、已開啟視窗、連線逾時與 Native Messaging 失敗，不啟動實際 Chrome／工具。
- 輸入框瀏覽器測試頁：`tests/prompt_editor_fixture.html`，以獨立設定檔的無頭 Chrome、`--allow-file-access-from-files --virtual-time-budget=10000 --dump-dom` 執行；`#results` 輸出四種情境的 JSON。僅測本機 contenteditable 與真實頁面模組，不連接 ChatGPT。
