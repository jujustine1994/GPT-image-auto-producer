import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const source = fs.readFileSync(new URL('../extension/worker.js', import.meta.url), 'utf8')
  .replace("'./providers/index.js'", JSON.stringify(new URL('../extension/providers/index.js', import.meta.url).href));

async function openFromExtension(t, {readyAfter = 0, nativeReply = {ok: true, result: 'launched'}, nativeError = false} = {}) {
  let now = 1000;
  let onMessage;
  let attempts = 0;
  let nativeCalls = 0;
  let successes = 0;
  t.mock.method(Date, 'now', () => now);
  t.mock.method(globalThis, 'setTimeout', (callback, delay) => {
    now += delay;
    queueMicrotask(callback);
    return 1;
  });
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.endsWith('local-config.json')) {
      return {ok: true, json: async () => ({port: 43191, token: 'test'})};
    }
    if (url.endsWith('/poll')) {
      attempts++;
      if (attempts <= readyAfter || successes) throw new TypeError('offline');
      successes++;
      return {ok: true, json: async () => ({command: null})};
    }
    throw new Error('unexpected request');
  });
  const event = {addListener() {}};
  globalThis.chrome = {
    runtime: {id: 'test', getURL: path => `chrome-extension://test/${path}`,
      getManifest: () => ({version: 'test'}), onInstalled: event, onStartup: event,
      onMessage: {addListener(listener) {onMessage = listener;}},
      async sendNativeMessage(host, message) {
        nativeCalls++;
        assert.equal(host, 'com.cth.gpt_image_producer');
        assert.deepEqual(message, {action: 'open'});
        if (nativeError) throw new Error('missing host');
        return nativeReply;
      }},
    alarms: {create() {}, onAlarm: event},
    storage: {session: {get: async () => ({})}, local: {set: async () => {}}},
  };
  const worker = 'data:text/javascript;base64,' + Buffer.from(source + `\n// ${t.name}`).toString('base64');
  await import(worker);
  const reply = await new Promise(resolve => {
    assert.equal(onMessage({type: 'open'}, {id: 'test'}, resolve), true);
  });
  await new Promise(resolve => setImmediate(resolve));
  return {reply, attempts, nativeCalls, successes};
}

test('opening the generator retries until its bridge starts', async t => {
  const {reply, attempts, nativeCalls, successes} = await openFromExtension(t, {readyAfter: 3});
  assert.equal(reply.ok, true);
  assert.equal(reply.connected, true);
  assert.ok(attempts >= 4);
  assert.equal(nativeCalls, 1);
  assert.equal(successes, 1);
});

test('an already open generator is focused and connected', async t => {
  const {reply, nativeCalls} = await openFromExtension(t, {nativeReply: {ok: true, result: 'focused'}});
  assert.equal(reply.result, 'focused');
  assert.equal(reply.connected, true);
  assert.equal(nativeCalls, 1);
});

test('a bridge that never starts returns a connection timeout', async t => {
  const {reply, attempts, nativeCalls} = await openFromExtension(t, {readyAfter: Infinity});
  assert.equal(reply.ok, true);
  assert.equal(reply.connected, false);
  assert.ok(attempts > 1 && attempts <= 100);
  assert.equal(nativeCalls, 1);
});

test('native launch failure does not start connection retries', async t => {
  const {reply, attempts} = await openFromExtension(t, {nativeError: true});
  assert.equal(reply.ok, false);
  assert.equal(reply.code, 'NATIVE_OPEN_FAILED');
  assert.equal(attempts, 0);
});
