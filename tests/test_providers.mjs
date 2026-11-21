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
  } finally {
    if (oldDocument === undefined) delete globalThis.document; else globalThis.document = oldDocument;
    if (oldLocation === undefined) delete globalThis.location; else globalThis.location = oldLocation;
  }
});

test('GPT status trusts a complete turn with images even when the stop button is stale', async () => {
  const {CONFIG, pageCommand} = PROVIDERS.gpt;
  const oldDocument = globalThis.document;
  const oldLocation = globalThis.location;
  let turnState = 'complete';
  let loading = false;
  const image = {complete: true, naturalWidth: 512, naturalHeight: 512, closest: () => null};
  const turn = {
    querySelectorAll: selector => selector === 'img' ? [image]
      : selector === CONFIG.turnState ? [{dataset: {talvtTurnState: turnState}}] : [],
    cloneNode: () => ({innerText: '', querySelectorAll: () => []}),
  };
  const form = {querySelectorAll: selector => selector === 'button'
    ? [{getAttribute: () => CONFIG.stopLabels[0]}] : []};
  globalThis.document = {
    title: '',
    querySelector: selector => selector === CONFIG.form ? form : selector === CONFIG.loading && loading ? {} : null,
    querySelectorAll: selector => selector === CONFIG.turn ? [turn] : [],
  };
  globalThis.location = {href: 'https://chatgpt.com/c/fixture'};
  try {
    // 背景分頁：送出鈕卡在「停止」，但回合已完成且圖片可讀
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'image');
    turnState = 'in_progress';
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'generating');
    turnState = 'complete';
    loading = true;
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 0})).state, 'generating');
    loading = false;
    assert.equal((await pageCommand(CONFIG, 'status', {afterTurn: 1})).state, 'generating');
  } finally {
    if (oldDocument === undefined) delete globalThis.document; else globalThis.document = oldDocument;
    if (oldLocation === undefined) delete globalThis.location; else globalThis.location = oldLocation;
  }
});
