// ChatGPT 頁面操作：所有元素定位與判斷文字集中在這個檔案。ChatGPT 改版時只改這裡。
// 實測日期與結果見 docs/PITFALLS.md。
//
// pageCommand 會被 chrome.scripting.executeScript 序列化後注入頁面執行，
// 所以函式本體不能用到外面的變數；設定一律從 CONFIG 以參數傳入。

export const BASE = 'https://chatgpt.com';
// 站台能力旗標：worker 的 submit 依此決定要不要做該站台專屬步驟
export const FLAGS = {chatModeSwitch: true, twoStepFetch: false};

export const CONFIG = {
  composer: 'form .ProseMirror[contenteditable="true"]',
  form: 'form',
  submit: 'form button[type="submit"]',
  fileInput: 'form input[type="file"][accept="image/*"][multiple]',
  fileInputFallback: 'input[type="file"][accept="image/*"][multiple]',
  plusLabels: ['新增檔案和更多內容', 'Add files and more', 'Add photos & files', '新增相片和檔案'],
  imageToolTexts: ['製作圖像', 'Create image', '建立圖像', '建立圖片'],
  toolPill: '[data-system-hint-type="picture_v2"]',
  modeGroup: '[role="group"]',
  chatModeTexts: ['對話', 'Chat'],
  stopLabels: ['停止', 'Stop', '停止產生', 'Stop generating', 'Stop streaming'],
  loading: '[data-testid="image-gen-loading-game-board"]',
  turn: '[data-turn-key]',
  turnState: '[data-talvt-turn-state]',
  userUnit: '[data-chatgpt-search-unit-key$=":user"]',
  loginButtons: '[data-testid="login-button"], a[href*="/auth/login"]',
  assistantPrefixes: ['ChatGPT 說：', 'ChatGPT said:', 'ChatGPT 說:'],
  // 拒絕：符合任一就回報 refused；runner 判定 R18 時最多補送三次。
  // R18 詞即使沒搭配「違反」也判被拒；不放單字「性」，避免一般文字回覆誤判。
  refusePatterns: ['內容政策', '違反', '色情', '不雅', '詐欺', '詐騙', '裸', '阻擋', '無法協助', '無法產生', '無法生成', '不能協助', '圖像生成失敗', '圖片生成失敗',
    'content policy', 'violate', "can't help", 'cannot help', "I can't create", "I can't generate", 'unable to generate',
    'Image generation failed'],
  // 產圖額度上限（刻意不含「工作使用量」：Work 額度用完時對話模式仍可產圖）
  limitPatterns: ['圖片生成速率限制', '生成速率限制', '速率限制', '圖片生成上限','圖像生成上限', '產生圖片的上限', '生成圖片的上限', '已達到上限', '已達上限', '達到使用上限',
    'image generation limit', 'image limit', "You've hit the", 'reached your limit', 'rate limit', 'usage cap', 'hit the limit'],
  // 關鍵字判斷（不依賴固定句型）：「額度字」與「時間字」各至少出現一個就算額度用完。
  // 例：「已達 Plus 方案的圖像生成要求上限…19 小時後重置」。上方 limitPatterns 只是額外保險。
  limitKeywords: {
    subject: ['上限', '額度', '配額', '速率限制', '用量', 'limit', 'quota', 'cap'],
    when: ['重置', '小時', '分鐘', '稍後', '之後再', '後再試', 'reset', 'hour', 'minute', 'try again', 'later'],
  },
  // 附件額度用完的提示不在助理回覆裡，而是對話下方的獨立文字（2026-12 改版：「你目前已用完附件額度。…清晨7:41 後再試。」）。
  // 句型很具體，直接掃整頁文字；刻意不含單獨的「附件額度」，避免快用完時的剩餘次數提醒誤判。
  noticePatterns: ['用完附件額度', '用完了附件額度', '附件額度已用完', 'used up your attachment', 'reached your attachment', 'attachment limit'],
  limitIgnore: ['工作使用量', 'Work usage', '使用 Work', 'continue using Work'],
  minImageSize: 200,
};

export async function pageCommand(cfg, action, args) {
  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => [...root.querySelectorAll(s)];
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const has = (text, list) => list.some(p => text.toLowerCase().includes(p.toLowerCase()));
  const isLimit = text => has(text, cfg.limitPatterns)
    || (has(text, cfg.limitKeywords.subject) && has(text, cfg.limitKeywords.when))
    || has(text, cfg.noticePatterns)
    || has(text, args.limitKeywords || []);
  // 頁面可能同時有兩個輸入框：隱藏殘留的首頁（home）與目前對話（thread）。
  // 首頁那個會一直顯示「停止」，必須取「看得見」的那個；全都看不見（尺寸 0）時退回最後一個。
  const composerEl = () => {
    const all = $$(cfg.composer);
    return all.find(e => e.getClientRects().length > 0) || all[all.length - 1] || null;
  };
  const form = () => composerEl()?.closest('form') || $(cfg.form);
  const formButtons = () => (form() ? $$('button', form()) : []);
  const label = b => b.getAttribute('aria-label') || '';

  function challenge() {
    return /just a moment|請稍候/i.test(document.title) || !!$('iframe[src*="challenges.cloudflare.com"]')
      || !!$('#challenge-form');
  }
  function loggedOut() { return !!$(cfg.loginButtons) && !composerEl(); }
  function generating() {
    return formButtons().some(b => cfg.stopLabels.includes(label(b))) || !!$(cfg.loading);
  }
  function modeButtons() {
    for (const g of $$(cfg.modeGroup)) {
      const bs = $$('button[aria-pressed]', g);
      if (bs.length === 2) return bs;
    }
    return null;
  }
  function chatButton() {
    const bs = modeButtons();
    if (!bs) return null;
    return bs.find(b => cfg.chatModeTexts.includes(b.innerText.trim())) || bs[0];
  }
  function turns() { return $$(cfg.turn); }
  function assistantImages(turn) {
    return $$('img', turn).filter(i => !i.closest(cfg.userUnit) && i.complete
      && i.naturalWidth >= cfg.minImageSize && i.naturalHeight >= cfg.minImageSize);
  }
  function assistantText(turn) {
    const clone = turn.cloneNode(true);
    $$(cfg.userUnit, clone).forEach(x => x.remove());
    $$('button', clone).forEach(x => x.remove());
    let text = clone.innerText || clone.textContent || '';
    for (const p of cfg.assistantPrefixes) {
      const i = text.lastIndexOf(p);
      if (i >= 0) { text = text.slice(i + p.length); break; }
    }
    return text.trim();
  }
  function bannerText() {
    return $$('aside[role="status"]', form() || document).map(a => a.innerText).join('\n');
  }
  function editorText() {
    const ed = composerEl();
    if (!ed) return '';
    // 直接讀取已渲染的文字；脫離頁面的 clone.innerText 可能把多行串成同一行。
    if (!$(cfg.toolPill, ed)) return ed.innerText || '';
    const clone = ed.cloneNode(true);
    $$(cfg.toolPill, clone).forEach(x => x.remove());
    return clone.innerText || '';
  }
  // 整頁中符合額度提示句型的那幾行（提示可能在助理回覆之外）；回報時只帶這幾行，方便解析恢復時間
  function pageNotice() {
    const body = (document.body && document.body.innerText) || '';
    return body.split('\n').map(norm).filter(l => l && has(l, cfg.noticePatterns)).join('\n');
  }
  function circles() { return form() ? $$('circle', form()).length : 0; }
  function thumbs() { return form() ? $$('img', form()).length : 0; }
  function needsUser() {
    if (challenge()) return 'challenge';
    if (loggedOut()) return 'login';
    return null;
  }

  switch (action) {
    case 'probe': {
      // submit 流程每一步前的狀態快照（單步、立即回傳；等待迴圈在 worker）
      const chat = chatButton();
      const banner = bannerText();
      return {
        needsUser: needsUser(),
        limit: banner && !has(banner, cfg.limitIgnore) && isLimit(banner) ? banner.slice(0, 500) : null,
        composer: !!composerEl(),
        chatMode: chat ? chat.getAttribute('aria-pressed') === 'true' : null,
        toolSelected: !!$(cfg.toolPill),
        menuItem: $$('button,[role^="menuitem"]').some(b => cfg.imageToolTexts.includes(b.innerText.trim().split('\n')[0].trim())),
        turnCount: turns().length,
        generating: generating(),
        thumbs: thumbs(),
        circles: circles(),
        fileInput: !!($(cfg.fileInput) || $(cfg.fileInputFallback)),
        url: location.href,
      };
    }
    case 'clickChatMode': {
      const b = chatButton();
      if (!b) return {ok: false};
      if (b.getAttribute('aria-pressed') !== 'true') b.click();
      return {ok: true};
    }
    case 'openToolMenu': {
      const b = formButtons().find(x => cfg.plusLabels.includes(label(x)));
      if (!b) return {ok: false};
      b.click();
      return {ok: true};
    }
    case 'clickImageTool': {
      const item = $$('button,[role^="menuitem"]').find(
        b => cfg.imageToolTexts.includes(b.innerText.trim().split('\n')[0].trim()));
      if (!item) return {ok: false};
      item.click();
      return {ok: true};
    }
    case 'upload': {
      const input = (form() && $(cfg.fileInput)) || $(cfg.fileInputFallback);
      if (!input) return {ok: false};
      const dt = new DataTransfer();
      for (const f of args.images) {
        const bin = atob(f.b64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        dt.items.add(new File([bytes], f.name, {type: f.mime}));
      }
      input.files = dt.files;
      input.dispatchEvent(new Event('change', {bubbles: true}));
      return {ok: true, accepted: input.files.length, inForm: !!input.closest('form'), count: args.images.length};
    }
    case 'uploadDiag': {
      // 上傳失敗時的診斷快照：只含結構與計數，不含 prompt、圖片內容或對話網址
      const forms = $$(cfg.form);
      const notices = $$('[role="alert"], [role="status"], [data-sonner-toast], [data-testid*="toast"]')
        .map(e => norm(e.innerText).slice(0, 120)).filter(Boolean).slice(0, 5);
      return {
        path: location.pathname === '/' ? '/' : '/c',
        forms: forms.length,
        composerForm: forms.indexOf(form()),
        thumbs: thumbs(),
        circles: circles(),
        fileInputs: $$('input[type="file"]').map(i => ({
          accept: i.accept, multiple: i.multiple, files: i.files ? i.files.length : 0,
          inComposerForm: !!form() && form().contains(i),
        })),
        notices,
      };
    }
    case 'insertPrompt': {
      const ed = composerEl();
      if (!ed) return {ok: false, reason: 'composer_missing'};
      ed.focus();
      const sel = window.getSelection();
      // 先清掉草稿，使用瀏覽器編輯指令同步更新編輯器狀態，不能只清 innerHTML。
      for (let attempt = 0; attempt < 3; attempt++) {
        const selection = document.createRange();
        selection.selectNodeContents(ed);
        sel.removeAllRanges();
        sel.addRange(selection);
        document.execCommand('delete', false);
        await sleep(100);
        if (!norm(editorText())) break;
      }
      if (norm(editorText())) return {ok: false, reason: 'composer_clear_failed'};
      const range = document.createRange();
      range.selectNodeContents(ed);
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
      const dt = new DataTransfer();
      dt.setData('text/plain', args.text);
      ed.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
      await sleep(300);
      return {ok: norm(editorText()) === norm(args.text), editor: norm(editorText()).slice(0, 80)};
    }
    case 'send': {
      const b = $(cfg.submit, form());
      if (!b || b.disabled) return {ok: false, turnCount: turns().length};
      const before = turns().length;
      b.click();
      return {ok: true, turnCount: before};
    }
    case 'status': {
      const nu = needsUser();
      if (nu) return {state: 'needs_user', message: nu, url: location.href};
      const all = turns();
      const url = location.href;
      if (generating() || all.length <= args.afterTurn) return {state: 'generating', url, turnCount: all.length};
      const last = all[all.length - 1];
      const st = $$(cfg.turnState, last).map(x => x.dataset.talvtTurnState).pop();
      if (st && st !== 'complete') return {state: 'generating', url, turnCount: all.length};
      if (assistantImages(last).length) return {state: 'image', url, turnCount: all.length};
      const text = assistantText(last);
      const banner = bannerText();
      // 有明確的額度提示就只回報提示那幾行，避免助理回覆裡的數字干擾恢復時間解析
      const notice = pageNotice();
      const limitSource = notice && !has(notice, cfg.limitIgnore) ? notice
        : [text, banner].filter(t => t && !has(t, cfg.limitIgnore)).join('\n');
      if (isLimit(limitSource)) return {state: 'limit', message: limitSource.slice(0, 500), url};
      if (!text) return {state: 'generating', url, turnCount: all.length};
      // reply 給工具寫進輸出資料夾的 _失敗清單.md（例如 R18 被擋的原文）
      if (has(text, cfg.refusePatterns)) return {state: 'refused', url, reply: text};
      return {state: 'text', url, reply: text};
    }
    case 'fetchImage': {
      const all = turns();
      const imgs = all.length ? assistantImages(all[all.length - 1]) : [];
      if (!imgs.length) return {ok: false};
      const images = await Promise.all(imgs.map(async img => {
        const response = await fetch(img.src);
        if (!response.ok) throw new Error(`image fetch HTTP ${response.status}`);
        const blob = await response.blob();
        const b64 = await new Promise((resolve, reject) => {
          const r = new FileReader();
          r.onload = () => resolve(String(r.result).split(',', 2)[1]);
          r.onerror = () => reject(new Error('read'));
          r.readAsDataURL(blob);
        });
        return {mime: blob.type, b64};
      }));
      return {ok: true, images, count: images.length};
    }
    default:
      return {ok: false, reason: 'unknown_action'};
  }
}
