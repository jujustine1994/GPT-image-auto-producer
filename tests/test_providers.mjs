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
