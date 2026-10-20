```
/*  ================================  *\
 *                                    *
 *          C  T  H                   *
 *        created by CTH              *
 *                                    *
\*  ================================  */
```

規則檔: windows-tool.md
類型: Windows 工具

# GPT 圖片產生器（GPT Image Auto Producer）

讀取生圖需求 MD，自動在你日常使用的 Chrome 裡開 ChatGPT 新對話、附上人物參考圖、貼上 prompt、等圖、存成 `<tag>.png`，並把 MD 的「已處理」改成 `true`。可以一次排 10 份 MD，撞到額度上限會自己等、時間到再接著跑。

## 執行方式

**第一次使用（只做一次）**

1. 雙擊 `GPT圖片產生器啟動器.vbs`，第一次會自動開黑色視窗安裝環境，一路按 Enter，等工具視窗出現（這一步會產生擴充功能的配對檔）
2. 打開 Chrome，網址列輸入 `chrome://extensions`
3. 右上角打開「開發人員模式」
4. 按「載入未封裝項目」，選這個專案裡的 `extension` 資料夾
5. 回到工具視窗，右上角變成綠色「● 擴充功能已連線」就完成了（最多等 30 秒；也可以點 Chrome 工具列的擴充功能圖示按「立即連接」）

**之後每次**

1. 雙擊 `GPT圖片產生器啟動器.vbs`（Chrome 沒開的話工具會自動幫你開；ChatGPT 要是登入狀態）
2. 等右上角變綠色「● 擴充功能已連線」；沒變綠也可以直接按開始，工具會等連上（最多 45 秒）再自動開始
3. 在佇列表格選好 MD 檔與輸出資料夾、共用參考圖資料夾
4. 按「▶ 開始」（會先自動掃描再開始）。只想先看會跑哪些圖、哪些會略過，可以先按「掃描」預覽，不花額度
5. 工具會自己開最小化的 Chrome 視窗在背景跑圖，不會動到滑鼠鍵盤，跑完自動關掉。工具視窗要開著，那幾個最小化的 ChatGPT 視窗不要點開打字或關掉
6. 一張約 40 秒～1 分半，加上每張之間隨機等待；撞到產圖速率限制（ChatGPT 回「需要等待約 N 分鐘」）會自動等完再接著跑

**想先試跑**：`test_run\` 有一份 2 張的測試 MD（`test.md`）和參考圖（`refs\`）。要重跑就把 `test.md` 裡兩段的「已處理：true」改回空白。

> 不想讓擴充功能圖示佔 Chrome 右上角：按工具列的拼圖圖示 → 在「GPT Image Producer」旁按圖釘取消固定。隱藏後照常運作。
>
> 修改過 `extension` 資料夾裡的檔案後，要到 `chrome://extensions` 按擴充功能卡片上的「重新載入」才會生效。

## 系統需求

- Windows 10/11
- Google Chrome 120 以上，已登入 ChatGPT（Plus）
- Python 3.13（首次執行由 uv 自動下載，不需要自己裝）

## 技術棧

- 語言：Python 3.13（tkinter）、JavaScript（Chrome MV3 擴充功能）
- 框架 / 套件：Pillow；測試用 pytest

## .gitignore 必含項目

venv/
__pycache__/
*.pyc
.env
*.log
logs/
cache/
runtime/
profiles/
extension/local-config.json
test_run/out/
