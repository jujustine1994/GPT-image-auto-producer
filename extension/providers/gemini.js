// Gemini（gemini.google.com/app）頁面操作：所有元素定位集中在這個檔案，改版只改這裡。
// 實測 2026-11-07：
// - 輸入框是 Quill，貼上事件無效，要用 execCommand('insertText')；送出鈕 aria「傳送訊息」。
// - 上傳：點「上傳與工具」後才會出現 input[accept^="image/"]；上傳完選單自動關閉，縮圖在 uploader-file-preview。
// - 畫面上的 generated-image 是 1024x572 的 blob 縮圖（fetch(blob) 被擋）；
//   取原圖要點「下載原尺寸」：頁面自己 fetch lh3.googleusercontent.com/rd-gg-dl/…=s0（2752x1536 JPEG），
//   最後插入 data: iframe 觸發瀏覽器下載（使用者 Chrome 開了「詢問儲存位置」會彈對話框）。
//   做法：點之前先 hook window.fetch 複製原圖回應，並用 MutationObserver 移除 data: iframe，
//   所以不會真的下載、也不會彈對話框。fetchImage 拆成 fetchStart／fetchPoll 兩步（worker 輪詢，頁面內不做長等待）。
//
// pageCommand 會被 chrome.scripting.executeScript 序列化後注入頁面執行，
// 函式本體不能用到外面的變數；設定一律從 CONFIG 以參數傳入。

export const BASE = 'https://gemini.google.com';
export const START_PATH = '/app';
export const FLAGS = {chatModeSwitch: false, twoStepFetch: true};

export const CONFIG = {
  composer: '.ql-editor[role="textbox"]',
  submit: 'button[aria-label="傳送訊息"]',
  menuButton: 'button[aria-label="上傳與工具"]',
  fileInput: 'input[type="file"][accept^="image/"]',
  previewImg: 'uploader-file-preview img',
  stopLabels: ['停止回覆', 'Stop response'],
  turn: 'model-response',
  messageContent: 'message-content',
  generatedImage: 'generated-image img',
  downloadButton: '[data-test-id="download-generated-image-button"] button',
  loginLinks: 'a[href*="ServiceLogin"], a[href*="accounts.google.com/signin"]',
  refusePatterns: ['無法生成', '無法產生', '無法協助', '不能協助', '違反', '安全政策', '政策',
    "can't generate", 'cannot generate', "can't help", 'cannot help', 'unable to', 'policy'],
  limitPatterns: ['已達上限', '達到上限', '使用上限', '配額', '稍後再試', 'limit reached', 'reached your limit', 'quota'],
  originalHost: 'rd-gg-dl',
  minImageSize: 200,
};

export async function pageCommand(cfg, action, args) {
  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => [...root.querySelectorAll(s)];
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const has = (text, list) => list.some(p => text.toLowerCase().includes(p.toLowerCase()));
  const label = b => b.getAttribute('aria-label') || '';

  function loggedOut() { return !!$(cfg.loginLinks) && !$(cfg.composer); }
  function needsUser() { return loggedOut() ? 'login' : null; }
  function generating() { return $$('button').some(b => cfg.stopLabels.includes(label(b))); }
  function turns() { return $$(cfg.turn); }
  function images(turn) {
    return $$(cfg.generatedImage, turn).filter(i => i.complete
      && i.naturalWidth >= cfg.minImageSize && i.naturalHeight >= cfg.minImageSize);
  }
  function replyText(turn) {
    const el = $(cfg.messageContent, turn) || turn;
    return (el.innerText || '').trim();
  }
  function editorText() { return $(cfg.composer)?.innerText || ''; }
  function thumbs() { return $$(cfg.previewImg).length; }
  function fileInput() { return $(cfg.fileInput); }

  // 點下載前先裝好：複製原圖回應、移除會觸發下載的 data: iframe
  function installHooks() {
    if (window.__gipGem) return;
    const state = window.__gipGem = {best: null, done: false, removed: 0};
    const originalFetch = window.fetch;
    window.fetch = async function (...a) {
      const res = await originalFetch.apply(this, a);
      try {
        const u = String((a[0] && a[0].url) || a[0]);
        if (u.includes(cfg.originalHost) && /googleusercontent|usercontent\.google/.test(u)) {
          res.clone().blob().then(b => {
            if (b.type.startsWith('image/') && (!state.best || b.size > state.best.size)) state.best = b;
          }).catch(() => {});
        }
      } catch { /* 不影響頁面自己的請求 */ }
      return res;
    };
    const scan = node => {
      if (node.nodeType !== 1) return;
      const list = node.tagName === 'IFRAME' ? [node] : $$('iframe', node);
      for (const f of list) {
        if ((f.getAttribute('src') || '').startsWith('data:') || f.hasAttribute('srcdoc')) {
          f.removeAttribute('src');
          f.remove();
          state.removed++;
          state.done = true;
        }
      }
    };
    new MutationObserver(ms => { for (const m of ms) for (const n of m.addedNodes) scan(n); })
      .observe(document, {childList: true, subtree: true});
  }

  switch (action) {
    case 'probe':
      return {
        needsUser: needsUser(),
        limit: null,
        composer: !!$(cfg.composer),
        chatMode: true,
        turnCount: turns().length,
        generating: generating(),
        thumbs: thumbs(),
        circles: 0,
        fileInput: !!($(cfg.menuButton) || fileInput()),
        url: location.href,
      };
    case 'upload': {
      if (!fileInput()) {
        const menu = $(cfg.menuButton);
        if (!menu) return {ok: false};
        menu.click();
        for (let i = 0; i < 20 && !fileInput(); i++) await sleep(150);
      }
      const input = fileInput();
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
      return {ok: true};
    }
    case 'insertPrompt': {
      const ed = $(cfg.composer);
      if (!ed) return {ok: false, reason: 'composer_missing'};
      ed.focus();
      for (let attempt = 0; attempt < 3; attempt++) {
        document.execCommand('selectAll', false);
        document.execCommand('delete', false);
        await sleep(100);
        if (!norm(editorText())) break;
      }
      if (norm(editorText())) return {ok: false, reason: 'composer_clear_failed'};
      const lines = String(args.text).split('\n');
      lines.forEach((line, i) => {
        if (i > 0) document.execCommand('insertParagraph', false);
        if (line) document.execCommand('insertText', false, line);
      });
      await sleep(300);
      return {ok: norm(editorText()) === norm(args.text), editor: norm(editorText()).slice(0, 80)};
    }
    case 'send': {
      const b = $(cfg.submit);
      if (!b || b.disabled || generating()) return {ok: false, turnCount: turns().length};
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
      const imgs = images(last);
      if (imgs.length) return {state: 'image', url, turnCount: all.length, count: imgs.length, sig: imgs[0].src};
      const text = replyText(last);
      if (!text) return {state: 'generating', url, turnCount: all.length};
      if (has(text, cfg.limitPatterns)) return {state: 'limit', message: text.slice(0, 500), url};
      if (has(text, cfg.refusePatterns)) return {state: 'refused', url, reply: text.slice(0, 300)};
      return {state: 'text', url, reply: text.slice(0, 300)};
    }
    case 'fetchStart': {
      const all = turns();
      const last = all.length ? all[all.length - 1] : null;
      const buttons = last ? $$(cfg.downloadButton, last) : [];
      if (!buttons.length) return {ok: false, reason: 'download_button_missing'};
      installHooks();
      window.__gipGem.best = null;
      window.__gipGem.done = false;
      buttons[0].click();
      return {ok: true};
    }
    case 'fetchPoll': {
      const state = window.__gipGem;
      if (!state || !state.done || !state.best) return {ok: false, pending: true};
      const blob = state.best;
      const b64 = await new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result).split(',', 2)[1]);
        r.onerror = () => reject(new Error('read'));
        r.readAsDataURL(blob);
      });
      return {ok: true, mime: blob.type, b64, count: 1};
    }
    default:
      return {ok: false, reason: 'unknown_action'};
  }
}
