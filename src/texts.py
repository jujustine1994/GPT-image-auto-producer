"""介面顯示文字。程式內部存英文代碼，只在顯示時查這裡轉中文（資料與顯示分離）。"""

STATUS_TEXT = {
    "ready": "待跑",
    "running": "進行中",
    "done": "完成",
    "skipped": "跳過",
    "failed": "失敗",
}

REASON_TEXT = {
    # MD 層級
    "processed": "已處理過",
    "pending_review": "狀態待審",
    "empty_prompt": "prompt 是空的",
    "cast_tbd": "出場人物待填",
    "failure_limit": "累計失敗次數已達設定門檻",
    "invalid_failure_count": "失敗次數須為 0 或正整數，請檢查 MD",
    # 檔案層級
    "base_missing": "底圖還沒生出來",
    "base_unknown": "底圖 tag 在這份 MD 找不到",
    "bad_tag": "tag 含檔名不能用的字元（\\ / : * ? \" < > | 或結尾是句點）",
    "done_field_missing": "缺少「- 已處理：」欄位，跑完無法標記",
    "unchecked": "未勾選，這次不跑",
    "too_many_refs": "參考圖（含底圖）超過這個 Wiro 模型的上限",
    # 執行結果
    "no_image": "補送後仍沒有出圖",
    "refused": "被 ChatGPT 拒絕",
    "refused_r18": "被 ChatGPT 拒絕（R18）",
    "moderation_blocked": "審查攔截（換新對話重送後仍被攔截，本輪跳過）",
    "timeout": "逾時沒出圖",
    "tab_lost": "工具分頁被關掉或導走",
    "error": "執行錯誤（看 log）",
    "writeback_failed": "存檔或寫回 MD 失敗",
}

ROW_ERROR_TEXT = {
    "md_missing": "找不到 MD 檔",
    "md_unreadable": "MD 檔讀不出來（請確認是 UTF-8）",
    "duplicate_tag": "MD 裡有重複的 tag，整份不跑",
    "out_missing": "輸出資料夾不存在",
    "ref_missing": "參考圖資料夾不存在",
}

NEEDS_USER_TEXT = {
    "login": "ChatGPT 沒有登入，請在 Chrome 登入後按「繼續」",
    "challenge": "ChatGPT 跳出安全驗證，請到工具開的 Chrome 視窗完成驗證後按「繼續」",
    "composer_missing": "找不到 ChatGPT 輸入框（網頁可能改版或沒載入完成）",
    "tool_missing": "找不到「製作圖像」工具（網頁可能改版）",
    "mode_switch_missing": "找不到頂部「對話／工作」切換鈕（網頁可能改版）",
    "upload_input_missing": "找不到上傳圖片的位置（網頁可能改版）",
    "composer_mismatch": "prompt 貼上後內容不一致，為避免送錯先停下",
    "composer_clear_failed": "無法清空輸入框的殘留文字，為避免混入舊內容先停下",
    "send_disabled": "送出鈕一直不能按",
    "tab_lost": "工具開的 ChatGPT 分頁被關掉或導到別的網址",
    "writeback_failed": "圖片存檔或寫回 MD 失敗（檔案可能被其他程式鎖住）",
    "extension_unreachable": "連不到 Chrome 擴充功能：請確認 Chrome 開著、擴充功能已載入",
    "open_tab_failed": "擴充功能無法開啟 ChatGPT 視窗",
    "consecutive_failures": "自動休息重送達設定輪數後，仍連續 3 張被拒或沒出圖，先停下來確認（可能是額度用完但工具沒認出來）",
    "wiro_auth": "Wiro API key 無效或沒有權限，請確認上方 API key 後按「繼續」",
    "wiro_balance": "Wiro 帳戶餘額不足，加值後按「繼續」",
    "wiro_budget": "已達本輪 Wiro 花費上限；要繼續就調高上限（或設 0 不限）再按「繼續」",
    "needs_user": "需要你處理",
    "failure_count_write_failed": "失敗次數無法寫回 MD，請確認檔案可寫入後按「繼續」",
}

STATE_TEXT = {
    "running": "執行中",
    "paused": "暫停中（進行中的圖會跑完）：可以改節奏、補送文字和佇列，按「繼續」套用",
    "stopping": "停止中：等手上正在產的圖跑完（約 1～3 分鐘），不會再送新的圖",
    "finished": "這一輪已結束",
}


def reason_text(code: str | None) -> str:
    if not code:
        return ""
    if code.startswith("missing_ref:"):
        return "缺參考圖：" + code.split(":", 1)[1]
    return REASON_TEXT.get(code, code)


def row_error_text(error: str) -> str:
    """'row 3: row_error:md_missing' → '第 3 列：找不到 MD 檔'"""
    head, _, code = error.partition(": row_error:")
    num = head.replace("row ", "").strip()
    return f"第 {num} 列：{ROW_ERROR_TEXT.get(code, code)}"


def needs_user_text(code: str) -> str:
    return NEEDS_USER_TEXT.get(code, f"需要你處理：{code}")
