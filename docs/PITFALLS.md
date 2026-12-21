# PITFALLS

## P7: 輸入框殘留草稿與多行比對（2026-10-25 本機 Chrome 重現）
- **問題**：貼上前只把游標移到最後，舊草稿會與新 prompt 串在一起；另有未掛載頁面的 `clone.innerText` 把 `New prompt<div>Second line</div>` 讀成 `New promptSecond line`，造成多行比對誤報。
- **解法**：選取輸入框全部內容，以 `document.execCommand('delete')` 清除並確認空白，再貼入新文字；不要直接改 `innerHTML`，以免編輯器狀態未同步。一般無工具標籤的輸入框直接讀實際 `innerText`，保留區塊換行。
- **驗證範圍**：`tests/prompt_editor_fixture.html` 以獨立無頭 Chrome 設定檔測試，未實測登入的 ChatGPT／ProseMirror；原有工具標籤分支維持既有去標籤讀取方式。

## P1: ChatGPT 頁面元素（2026-10-20 實測，zh-TW 介面，Plus 帳號）
- **問題**：ChatGPT 改版頻繁、aria-label 會跟介面語言變
- **解法**：所有定位集中在 `extension/providers/chatgpt.js` 的 `CONFIG`。實測結果：
  - 輸入框 `form .ProseMirror[contenteditable="true"]`；用 `paste` ClipboardEvent 插入可保留換行與縮排
  - 模式切換：`[role="group"]` 內兩個 `button[aria-pressed]`（對話／工作），`aria-pressed="true"` 是目前模式。2026-12-22 實測改版後頂部切換鈕整個消失（首頁只剩輸入框旁的「即時」模型選單），預設即對話；worker 找不到按鈕（`chatMode === null`）就直接繼續，只有按鈕存在且停在「工作」才切換，切不過去才回 `mode_switch_missing`
  - 製作圖像（已停用）：原本點「新增檔案和更多內容」→ 點「製作圖像」；2026-10-20 使用者確認選單已沒有這個項目，工具改成不選，對話模式直接用 prompt 產圖
  - 上傳：`form input[type=file][accept="image/*"][multiple]`，設 files＋`change`；完成＝縮圖數到位且 form 內 `circle`（進度圈）消失
  - 送出 `form button[type=submit]`；生成中有「停止」按鈕或 `[data-testid="image-gen-loading-game-board"]`
  - 對話：`[data-turn-key]` 一個 turn 含使用者＋助理；`[data-talvt-turn-state="complete"]` 表示結束；使用者區塊 `[data-chatgpt-search-unit-key$=":user"]`
  - 生成圖是 `blob:` 網址，在頁面內 `fetch(src)` 可拿到原尺寸 PNG（實測 1254×1254 約 1.2–1.6 MB），不需額外網域權限
- **禁止**：用 aria-label 判斷模式按鈕或送出鈕（會跟語言變）

## P2: 頁面剛載入時點擊會被忽略
- **問題**：導到新對話後立刻點「工作」沒反應，第二次點才切換
- **原因**：輸入框已出現但 React 還沒接上事件
- **解法**：worker 對模式切換重試最多 5 次（每次等 2 秒）

## P3: Work 額度橫幅不是產圖上限
- **問題**：`form aside[role=status]` 顯示「你的工作使用量暫時已用完…於 星期日 重置」
- **解法**：`limitIgnore` 排除含「工作使用量」的文字；對話模式仍可產圖（使用者 2026-10-20 確認）

## P4: 產圖速率限制是助理的文字回覆，不是橫幅
- **問題**：產太快時 ChatGPT 直接回「目前因圖片生成速率限制，無法產生新的…，需要等待約 3 分鐘。」，原本會被當成「只回文字」→ 補送 → 標失敗
- **解法**：`limitPatterns` 加「速率限制」系列；`limits.py` 的相對時間觸發詞加「等待」，才解析得出「等待約 3 分鐘」
- **注意**：還沒在工具實跑中撞到過，第一次撞到要確認會自動等待

## P6: 多設定檔與視窗被還原（沿用 Civit Helper 實測）
- **問題**：多 Chrome 設定檔的人直接開 chrome.exe 會跳「選擇設定檔」，擴充功能不會啟動；擴充功能端 `chrome.windows.create/update` 的 `state:'minimized'` 在 Windows 上無效：Chrome 自己回報已縮小，實際視窗一直是還原狀態（Civit 2026-10-20 run_id=35，IsIconic 一直 False）
- **解法**：`chrome.extension_profile()` 從 `Local State` 與各設定檔的 Preferences 找擴充功能 ID，帶 `--profile-directory`；找不到或還沒配對就用 `last_used`。縮小改由 Python：`chrome.ToolWindows` 包住 runner 的 `openTab`（指令期間每 0.2 秒用 Win32 縮小新冒出的 Chrome 視窗），每次 submit 後再補縮一次
- **禁止**：在 worker 裡用 `chrome.windows.update(state:'minimized')` 當作縮小手段（看起來有寫，實際沒效果）

## P5: 200% 縮放螢幕上視窗被切
- **問題**：固定 `geometry("1180x900")`，在 2880x1800（200%）螢幕上只看得到佇列，狀態清單在視窗外、邊框拉不到；Treeview `rowheight=26` 字被切
- **解法**：視窗依 `winfo_reqheight` 與螢幕高度計算；列高用字型 `linespace + 8`

## P9: 附件額度用完的提示在助理回覆之外（2026-12 改版）
- **問題**：額度用完時對話下方多一行「你目前已用完附件額度。升級方案以取得更多，或清晨7:41 後再試。」，不在助理回覆或 `aside[role=status]` 內；助理同時回的拒絕文字可能含「性」而被當 R18 反覆重試，最後 `no_image`
- **解法**：`noticePatterns` 掃整頁文字，命中回報 `limit` 並只帶提示行；`limits.py` 認得清晨／凌晨／早上／傍晚
- **注意**：提示實際 DOM 位置未實測，所以掃整頁；句型改了要更新 `noticePatterns`。不要放單獨的「附件額度」（快用完的提醒會誤判）

## P8: ChatGPT 頁面有兩個輸入框，抓第一個會讀到殘留的「停止」
- **問題**：頁面同時存在隱藏的首頁輸入框（`data-composer-placement="home"`，尺寸 0×0、送出鈕卡在「停止」）和可見的對話輸入框（`thread`）。`querySelector` 取第一個（home）時：`status` 永遠 `generating`（有圖或拒絕文字也進不了取圖／補送）、補送文字插到隱藏輸入框而 `send_disabled`（2026-11-21 實測，18 筆 timeout、R18 補送失效）
- **解法**：`composerEl()` 取 `getClientRects().length > 0` 的輸入框，沒有就退回最後一個；`form()`、`send`、`insertPrompt` 等都經過它
- **禁止**：用重載原對話、重送 prompt、點停止鈕、偽造 `visibilityState`／rAF 當修法（皆實測無效或治標）；不要再用 `$(cfg.composer)` 直接取第一個輸入框
