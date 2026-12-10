import assert from 'node:assert/strict';
import test from 'node:test';

import {DEFAULT_PROVIDER, PROVIDERS, providerOf, startUrl} from '../extension/providers/index.js';

test('every provider exposes the same contract', () => {
  assert.deepEqual(Object.keys(PROVIDERS).sort(), ['gemini', 'gpt', 'grok']);
  for (const [name, provider] of Object.entries(PROVIDERS)) {
    assert.match(provider.BASE, /^https:\/\/[^/]+$/, `${name} BASE must be an origin without path`);
    assert.equal(typeof provider.pageCommand, 'function', name);
    assert.equal(typeof provider.CONFIG, 'object', name);
    assert.equal(typeof provider.FLAGS.chatModeSwitch, 'boolean', name);
    assert.equal(typeof provider.FLAGS.twoStepFetch, 'boolean', name);
  }
});

test('unknown provider falls back to the default and start urls are built from BASE', () => {
  assert.equal(providerOf('nope'), PROVIDERS[DEFAULT_PROVIDER]);
  assert.equal(startUrl(PROVIDERS.gpt), 'https://chatgpt.com/');
  assert.equal(startUrl(PROVIDERS.grok), 'https://grok.com/');
  assert.equal(startUrl(PROVIDERS.gemini), 'https://gemini.google.com/app');
});

test('unknown page actions are rejected without touching the page', async () => {
  for (const provider of Object.values(PROVIDERS)) {
    // 在沒有 document 的環境，函式在 switch 前只定義 helper，不會碰 DOM
    const reply = await provider.pageCommand(provider.CONFIG, 'nope', {});
    assert.deepEqual(reply, {ok: false, reason: 'unknown_action'});
  }
});

test('GPT status preserves the full latest assistant reply and prioritizes image and limit', async () => {
  const {CONFIG, pageCommand} = PROVIDERS.gpt;
  const oldDocument = globalThis.document;
  const oldLocation = globalThis.location;
  let text = '一般說明。'.repeat(100) + '錯誤代碼：moderation_blocked';
  let images = [];
  const turn = {
    querySelectorAll: selector => selector === 'img' ? images : [],
    cloneNode: () => ({innerText: text, querySelectorAll: () => []}),
  };
  globalThis.document = {
    title: '',
    querySelector: () => null,
    querySelectorAll: selector => selector === CONFIG.turn ? [turn] : [],
  };
  globalThis.location = {href: 'https://chatgpt.com/c/fixture'};
  try {
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).reply, text);
    text += ' 無法生成';
    const refusal = await pageCommand(CONFIG, 'status', {afterTurn: 0});
    assert.equal(refusal.state, 'refused');
    assert.equal(refusal.reply, text);
    images = [{complete: true, naturalWidth: 512, naturalHeight: 512, closest: () => null}];
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'image');
    images = [];
    text += ' 圖片生成速率限制';
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'limit');
    // 實際出現過、固定句型對不到的額度訊息：靠「上限＋小時／重置」組合辨識
    text = '你已達 Plus 方案的圖像生成要求上限。上限將於 19 小時 後重置，屆時即可建立更多圖像。\n\n目前無法使用圖像生成工具，因此這次未能依照四張參考照片建立影像';
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'limit');
    // 句型改了也要認得（只剩關鍵字）
    text = '本日圖像額度已用完，約 3 小時後可再使用。';
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'limit');
    text = 'Image quota used up. It resets in 45 minutes.';
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'limit');
    text = '一般說明，沒有額度問題。';
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'text');
    text = '你的方案目前可用額度不足，無法建立圖像，但 清晨7:00 後 就會有更多額度可用。';
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0, limitKeywords: ['額度不足']})).state, 'limit');
    text = '無法生成，額度不足';
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0, limitKeywords: ['額度不足']})).state, 'limit');
  } finally {
    if (oldDocument === undefined) delete globalThis.document; else globalThis.document = oldDocument;
    if (oldLocation === undefined) delete globalThis.location; else globalThis.location = oldLocation;
  }
});

test('GPT detects the attachment-quota notice that sits outside the assistant reply', async () => {
  const {CONFIG, pageCommand} = PROVIDERS.gpt;
  const oldDocument = globalThis.document;
  const oldLocation = globalThis.location;
  const notice = '你目前已用完附件額度。升級方案以取得更多，或清晨7:41 後再試。';
  let reply = '抱歉，我無法生成這種結合性癖服裝、頸部固定及人體家具化姿勢的圖像。';
  let bodyText = `${reply}\n複製\n${notice}\n升級至 Pro`;
  const turn = {
    querySelectorAll: selector => selector === CONFIG.turnState ? [{dataset: {talvtTurnState: 'complete'}}] : [],
    cloneNode: () => ({innerText: reply, querySelectorAll: () => []}),
  };
  globalThis.document = {
    title: '',
    get body() { return {innerText: bodyText}; },
    querySelector: () => null,
    querySelectorAll: selector => selector === CONFIG.turn ? [turn] : [],
  };
  globalThis.location = {href: 'https://chatgpt.com/c/fixture'};
  try {
    const limit = await pageCommand(CONFIG, 'status', {afterTurn: 0});
    assert.equal(limit.state, 'limit');
    assert.equal(limit.message, notice);
    // 提示就在助理回覆裡也要認得
    reply = `抱歉，我無法生成。\n${notice}`;
    bodyText = reply;
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'limit');
    // 沒有提示時，同樣的拒絕回覆仍是 refused，不能被誤判成額度
    reply = '抱歉，我無法生成這種圖像。';
    bodyText = reply;
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'refused');
    // 快用完的剩餘次數提醒不算用完
    bodyText = `${reply}\n你還剩 2 個附件額度。`;
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'refused');
  } finally {
    if (oldDocument === undefined) delete globalThis.document; else globalThis.document = oldDocument;
    if (oldLocation === undefined) delete globalThis.location; else globalThis.location = oldLocation;
  }
});

test('GPT reads the visible thread composer, not the stale hidden home composer', async () => {
  const {CONFIG, pageCommand} = PROVIDERS.gpt;
  const oldDocument = globalThis.document;
  const oldLocation = globalThis.location;
  let text = 'ChatGPT 說：這個要求違反內容政策，我無法生成這張圖片。';
  let images = [];
  const stopButton = {getAttribute: () => CONFIG.stopLabels[0]};
  const idleButton = {getAttribute: () => '開始語音對話'};
  const homeForm = {querySelectorAll: selector => selector === 'button' ? [stopButton] : []};
  const threadForm = {querySelectorAll: selector => selector === 'button' ? [idleButton] : []};
  // 隱藏的 home 輸入框：尺寸 0、殘留「停止」；可見的 thread 輸入框才是目前對話
  const homeEditor = {closest: () => homeForm, getClientRects: () => []};
  const threadEditor = {closest: () => threadForm, getClientRects: () => [{}]};
  const turn = {
    querySelectorAll: selector => selector === 'img' ? images
      : selector === CONFIG.turnState ? [{dataset: {talvtTurnState: 'complete'}}] : [],
    cloneNode: () => ({innerText: text, querySelectorAll: () => []}),
  };
  globalThis.document = {
    title: '',
    querySelector: selector => selector === CONFIG.composer ? homeEditor : null,
    querySelectorAll: selector => selector === CONFIG.composer ? [homeEditor, threadEditor]
      : selector === CONFIG.turn ? [turn] : [],
  };
  globalThis.location = {href: 'https://chatgpt.com/c/fixture'};
  try {
    const refusal = await pageCommand(CONFIG, 'status', {afterTurn: 0});
    assert.equal(refusal.state, 'refused');
    assert.match(refusal.reply, /違反內容政策/);
    images = [{complete: true, naturalWidth: 512, naturalHeight: 512, closest: () => null}];
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'image');
    assert.equal((await pageCommand(CONFIG, 'probe', {})).generating, false);
    // 只剩隱藏的輸入框（例如全部尺寸為 0）時退回最後一個，不會變成找不到
    threadEditor.getClientRects = () => [];
    assert.equal((await pageCommand(CONFIG, 'probe', {})).composer, true);
  } finally {
    if (oldDocument === undefined) delete globalThis.document; else globalThis.document = oldDocument;
    if (oldLocation === undefined) delete globalThis.location; else globalThis.location = oldLocation;
  }
});

test('GPT uploadDiag reports structure and counts only, never prompt or image content', async () => {
  const {CONFIG, pageCommand} = PROVIDERS.gpt;
  const oldDocument = globalThis.document;
  const oldLocation = globalThis.location;
  const input = {accept: 'image/*', multiple: true, files: {length: 2}, closest: () => form, contains: () => true};
  const form = {
    querySelectorAll: s => s === 'img' ? [{}] : s === 'circle' ? [{}, {}] : [],
    contains: el => el === input,
  };
  const editor = {closest: () => form, getClientRects: () => [{}]};
  const toast = {innerText: '  已達檔案上傳上限  '};
  globalThis.document = {
    title: '',
    querySelector: () => null,
    querySelectorAll: s => s === CONFIG.composer ? [editor] : s === CONFIG.form ? [form]
      : s === 'input[type="file"]' ? [input] : s.includes('role="alert"') ? [toast] : [],
  };
  globalThis.location = {pathname: '/c/secret-id', href: 'https://chatgpt.com/c/secret-id'};
  try {
    const diag = await pageCommand(CONFIG, 'uploadDiag', {});
    assert.equal(diag.path, '/c');
    assert.equal(diag.thumbs, 1);
    assert.equal(diag.circles, 2);
    assert.equal(diag.composerForm, 0);
    assert.deepEqual(diag.fileInputs, [{accept: 'image/*', multiple: true, files: 2, inComposerForm: true}]);
    assert.deepEqual(diag.notices, ['已達檔案上傳上限']);
    assert.ok(!JSON.stringify(diag).includes('secret-id'));
  } finally {
    if (oldDocument === undefined) delete globalThis.document; else globalThis.document = oldDocument;
    if (oldLocation === undefined) delete globalThis.location; else globalThis.location = oldLocation;
  }
});
