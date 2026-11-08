// Grok（grok.com 聊天頁）頁面操作：所有元素定位集中在這個檔案，改版只改這裡。
// 實測 2026-11-07：貼上事件可輸入、送出鈕 form button[type=submit]、
// 生成中送出鈕 aria-label＝「停止模型響應」、成品圖 img[src*="/generated/"]（assets.grok.com，頁面內可 fetch，JPEG）。
//
// pageCommand 會被 chrome.scripting.executeScript 序列化後注入頁面執行，
// 函式本體不能用到外面的變數；設定一律從 CONFIG 以參數傳入。

export const BASE = 'https://grok.com';
export const FLAGS = {chatModeSwitch: false, twoStepFetch: false};

export const CONFIG = {
  composer: 'form .ProseMirror[contenteditable="true"]',
  form: 'form',
  submit: 'form button[type="submit"]',
  fileInput: 'form input[type="file"][name="files"]',
  fileInputFallback: 'input[type="file"][name="files"]',
  stopLabels: ['停止模型響應', '停止模型回應', 'Stop model response', 'Stop'],
  turn: '[id^="response-"]',
  assistantMark: '[data-testid="assistant-message"]',
  generatedImage: 'img[src*="/generated/"]',
  loginButtons: 'a[href*="/sign-in"], a[href*="/sign-up"]',
  refusePatterns: ['無法生成此圖片', '未通過審核', '未通过审核', '請換個試試', '请换个试试',
    'content moderated', 'try a different idea', 'try a different one', "can't generate this image", "couldn't generate this image",
    "didn't pass", 'did not pass', 'moderation', 'idea was not approved',
    '違反', '內容政策', '無法生成', '無法產生', '無法協助', '不能協助', '拒絕',
    'content policy', 'violate', "can't generate", 'cannot generate', "can't help", 'cannot help', 'unable to generate'],
  limitPatterns: ['已達', '上限', '速率限制', '稍後再試', '額度', 'rate limit', 'limit reached', 'too many requests', 'usage limit'],
  minImageSize: 200,
};

export async function pageCommand(cfg, action, args) {
  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => [...root.querySelectorAll(s)];
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const has = (text, list) => list.some(p => text.toLowerCase().includes(p.toLowerCase()));
  const form = () => $(cfg.composer)?.closest('form') || $(cfg.form);
  const formButtons = () => (form() ? $$('button', form()) : []);
  const label = b => b.getAttribute('aria-label') || '';

  function challenge() {
    return /just a moment|請稍候/i.test(document.title) || !!$('iframe[src*="challenges.cloudflare.com"]')
      || !!$('#challenge-form');
  }
  function loggedOut() { return !!$(cfg.loginButtons) && !$(cfg.composer); }
  function generating() { return formButtons().some(b => cfg.stopLabels.includes(label(b))); }
  function turns() { return $$(cfg.turn); }
  function isAssistant(turn) { return !!$(cfg.assistantMark, turn); }
  function images(turn) {
    return $$(cfg.generatedImage, turn).filter(i => i.src);
  }
  function assistantText(turn) {
    const clone = turn.cloneNode(true);
    $$('button', clone).forEach(x => x.remove());
    return (clone.innerText || clone.textContent || '').trim();
  }
  function editorText() { return $(cfg.composer)?.innerText || ''; }
  function thumbs() { return form() ? $$('img', form()).length : 0; }
  function needsUser() {
    if (challenge()) return 'challenge';
    if (loggedOut()) return 'login';
    return null;
  }

  // 縮小視窗時頁面會判定為隱藏，Grok 不渲染圖片；讓它以為自己可見
  try {
    Object.defineProperty(document, 'hidden', {get: () => false, configurable: true});
    Object.defineProperty(document, 'visibilityState', {get: () => 'visible', configurable: true});
    document.dispatchEvent(new Event('visibilitychange'));
  } catch { /* 已覆寫過就略過 */ }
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
        fileInput: !!($(cfg.fileInput) || $(cfg.fileInputFallback)),
        url: location.href,
      };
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
      return {ok: true};
    }
    case 'insertPrompt': {
      // 分頁剛載完時編輯器可能還沒初始化好：先等它出現，貼上後對不上就清掉重貼
      for (let i = 0; i < 40 && !$(cfg.composer); i++) await sleep(200);
      if (!$(cfg.composer)) return {ok: false, reason: 'composer_missing'};
      const sel = window.getSelection();
      let last = '';
      for (let round = 0; round < 5; round++) {
        const ed = $(cfg.composer);
        if (!ed) { await sleep(500); continue; }
        ed.focus();
        for (let attempt = 0; attempt < 3; attempt++) {
          const selection = document.createRange();
          selection.selectNodeContents(ed);
          sel.removeAllRanges();
          sel.addRange(selection);
          document.execCommand('delete', false);
          await sleep(100);
          if (!norm(editorText())) break;
        }
        if (norm(editorText())) { await sleep(500); continue; }
        const range = document.createRange();
        range.selectNodeContents(ed);
        range.collapse(false);
        sel.removeAllRanges();
        sel.addRange(range);
        const dt = new DataTransfer();
        dt.setData('text/plain', args.text);
        ed.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
        await sleep(400);
        last = norm(editorText());
        if (last === norm(args.text)) return {ok: true, editor: last.slice(0, 80), round};
        await sleep(600);
      }
      return {ok: false, reason: 'composer_mismatch', editor: last.slice(0, 80)};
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
      if (!isAssistant(last)) return {state: 'generating', url, turnCount: all.length};
      const imgs = images(last);
      if (imgs.length) return {state: 'image', url, turnCount: all.length, count: imgs.length, sig: imgs[0].src};
      const text = assistantText(last);
      // 只剩「Grok」標籤與「運作了 Ns」＝圖片還沒出現，繼續等，不要當成文字回覆去追問
      const bare = text.replace(/^Grok/i, '').replace(/運作了\s*\d+\s*s?/g, '').trim();
      if (!bare) return {state: 'generating', url, turnCount: all.length, waitingImage: true};
      if (has(text, cfg.limitPatterns)) return {state: 'limit', message: text.slice(0, 500), url};
      if (has(text, cfg.refusePatterns)) return {state: 'refused', url, reply: text.slice(0, 300)};
      return {state: 'text', url, reply: text.slice(0, 300)};
    }
    case 'fetchImage': {
      const all = turns();
      const imgs = all.length ? images(all[all.length - 1]) : [];
      if (!imgs.length) return {ok: false};
      const blob = await (await fetch(imgs[0].src, {credentials: 'include'})).blob();
      const b64 = await new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result).split(',', 2)[1]);
        r.onerror = () => reject(new Error('read'));
        r.readAsDataURL(blob);
      });
      return {ok: true, mime: blob.type, b64, count: imgs.length};
    }
    default:
      return {ok: false, reason: 'unknown_action'};
  }
}
