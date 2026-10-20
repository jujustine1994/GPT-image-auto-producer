// MV3 service worker：向本機工具輪詢指令，在工具自己開的 ChatGPT 視窗裡執行。
// 架構沿用 Civit Helper（由內往外拉指令，不使用 CDP）。
import {CONFIG, pageCommand} from './chatgpt.js';

const BASE = 'https://chatgpt.com';
const MARKER_KEY = 'gip-owned';
const DIRECT_OPS = new Set(['ping', 'status', 'fetchImage']);  // 結果大或可重做，不進 storage.session
let polling = false;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const fail = (code, message) => { const error = new Error(message || code); error.code = code; throw error; };

// ---- 分頁歸屬 ----

async function ownedTabs() {
  const {ownedTabs: saved} = await chrome.storage.session.get('ownedTabs');
  return saved || {};
}

async function saveOwned(map) { await chrome.storage.session.set({ownedTabs: map}); }

async function waitLoaded(tabId, ms = 45000) {
  const until = Date.now() + ms;
  while (Date.now() < until) {
    let tab;
    try { tab = await chrome.tabs.get(tabId); } catch { fail('TAB_CLOSED', 'tab closed'); }
    if (tab.status === 'complete') return tab;
    await sleep(250);
  }
  fail('LOAD_TIMEOUT', 'tab load timeout');
}

// Windows 上 Chrome 可能無視 state:'minimized'，或在導航時把視窗還原（Civit Helper 實測），每次導航後補縮一次
async function keepMinimized(windowId) {
  try {
    const win = await chrome.windows.get(windowId);
    if (win.state !== 'minimized') await chrome.windows.update(windowId, {state: 'minimized', focused: false});
  } catch { /* 視窗不見了交給 verifyTab 判斷 */ }
}

async function verifyTab(tabId) {
  const owned = await ownedTabs();
  const saved = owned[tabId];
  if (!saved) fail('TAB_CLOSED', 'tab not owned');
  let tab;
  try { tab = await chrome.tabs.get(Number(tabId)); } catch { fail('TAB_CLOSED', 'tab closed'); }
  if (!tab.url?.startsWith(BASE + '/')) fail('WRONG_TAB', 'tab navigated away');
  const results = await chrome.scripting.executeScript({target: {tabId: tab.id},
    func: key => sessionStorage.getItem(key), args: [MARKER_KEY]});
  if (results[0]?.result !== saved.marker) fail('WRONG_TAB', 'marker mismatch');
  return {tab, saved};
}

async function page(tabId, action, args = {}) {
  const results = await chrome.scripting.executeScript({target: {tabId: Number(tabId)}, world: 'MAIN',
    func: pageCommand, args: [CONFIG, action, args]});
  return results[0]?.result;
}

// 在 worker 端輪詢頁面狀態（頁面內不做長等待，避免背景分頁被節流）
async function waitFor(tabId, predicate, ms, step = 400) {
  const until = Date.now() + ms;
  let last;
  while (Date.now() < until) {
    last = await page(tabId, 'probe');
    if (last?.needsUser) fail('NEEDS_USER', last.needsUser);
    if (predicate(last)) return last;
    await sleep(step);
  }
  return null;
}

// ---- 指令 ----

async function openTab() {
  const win = await chrome.windows.create({url: BASE + '/', type: 'normal', state: 'minimized', focused: false});
  const tab = win.tabs?.[0];
  if (!tab?.id) fail('WINDOW_FAILED', 'cannot create window');
  await keepMinimized(win.id);
  await waitLoaded(tab.id);
  const marker = crypto.randomUUID();
  await chrome.scripting.executeScript({target: {tabId: tab.id},
    func: (key, value) => sessionStorage.setItem(key, value), args: [MARKER_KEY, marker]});
  const owned = await ownedTabs();
  owned[tab.id] = {marker, windowId: win.id};
  await saveOwned(owned);
  return {tabId: tab.id};
}

async function closeTab(tabId) {
  const owned = await ownedTabs();
  const saved = owned[tabId];
  if (!saved) return {closed: true};
  delete owned[tabId];
  await saveOwned(owned);
  let tab;
  try { tab = await chrome.tabs.get(Number(tabId)); } catch { return {closed: true}; }
  if (tab.windowId !== saved.windowId) return {closed: false};  // 使用者把分頁拖走了，留給使用者
  const tabs = await chrome.tabs.query({windowId: saved.windowId});
  if (tabs.length === 1) await chrome.windows.remove(saved.windowId);
  else await chrome.tabs.remove(Number(tabId));
  return {closed: true};
}

async function closeTabs() {
  for (const id of Object.keys(await ownedTabs())) {
    try { await closeTab(id); } catch { /* 已關閉的分頁略過 */ }
  }
  return {closed: true};
}

async function selectImageTool(tabId) {
  let state = await page(tabId, 'probe');
  if (state.toolSelected) return;
  // 頁面剛載入或分頁在背景時，第一次點「+」常被忽略，多試幾次
  for (let attempt = 0; attempt < 4 && !state.toolSelected; attempt++) {
    await page(tabId, 'openToolMenu');
    if (!await waitFor(tabId, p => p.menuItem, 5000)) continue;
    await page(tabId, 'clickImageTool');
    state = await waitFor(tabId, p => p.toolSelected, 5000) || state;
  }
  if (!state.toolSelected) fail('NEEDS_USER', 'tool_missing');
}

async function typeAndSend(tabId, text, expiresAt) {
  const inserted = await page(tabId, 'insertPrompt', {text});
  if (!inserted?.ok) fail('NEEDS_USER', inserted?.reason || 'composer_mismatch');
  if (Date.now() >= expiresAt) fail('EXPIRED', 'command expired before send');
  let sent;
  for (let i = 0; i < 25; i++) {
    sent = await page(tabId, 'send');
    if (sent?.ok) return sent.turnCount;
    await sleep(400);
  }
  fail('NEEDS_USER', 'send_disabled');
}

async function submit(command) {
  const {tab} = await verifyTab(command.tabId);
  await chrome.tabs.update(tab.id, {url: BASE + '/'});
  // 先等導航真的開始：否則會讀到舊頁面的 complete，在即將被換掉的頁面上傳圖片
  for (let i = 0; i < 25; i++) {
    const t = await chrome.tabs.get(tab.id);
    if (t.status === 'loading') break;
    await sleep(200);
  }
  await waitLoaded(tab.id);
  await keepMinimized(tab.windowId);
  await verifyTab(command.tabId);
  const ready = await waitFor(tab.id, p => p.composer, 30000);
  if (!ready) fail('NEEDS_USER', 'composer_missing');
  if (ready.limit) fail('LIMIT', ready.limit);
  // 使用者要求：一定在「對話」模式，不能是「工作」
  if (ready.chatMode === null) fail('NEEDS_USER', 'mode_switch_missing');
  if (!ready.chatMode) {
    // 頁面剛載入時 React 可能還沒接上事件，點擊會被忽略，所以重試幾次
    let switched = null;
    for (let attempt = 0; attempt < 5 && !switched; attempt++) {
      await page(tab.id, 'clickChatMode');
      switched = await waitFor(tab.id, p => p.chatMode === true && p.composer, 2000);
    }
    if (!switched) fail('NEEDS_USER', 'mode_switch_missing');
  }
  await selectImageTool(tab.id);
  const images = command.images || [];
  if (images.length) {
    const before = await page(tab.id, 'probe');
    if (!before.fileInput) fail('NEEDS_USER', 'upload_input_missing');
    const uploaded = await page(tab.id, 'upload', {images});
    if (!uploaded?.ok) fail('NEEDS_USER', 'upload_input_missing');
    const done = await waitFor(tab.id,
      p => p.thumbs >= before.thumbs + images.length && p.circles <= before.circles, 90000, 700);
    if (!done) fail('UPLOAD_FAILED', 'upload not finished');
  }
  const turnCount = await typeAndSend(tab.id, command.prompt, command.expiresAt);
  return {turnCount};
}

async function followUp(command) {
  const {tab} = await verifyTab(command.tabId);
  await selectImageTool(tab.id);
  const turnCount = await typeAndSend(tab.id, command.text, command.expiresAt);
  return {turnCount};
}

export async function dispatch(command) {
  if (Date.now() >= command.expiresAt) fail('EXPIRED', 'command expired');
  switch (command.op) {
    case 'ping': return {version: chrome.runtime.getManifest().version, extensionId: chrome.runtime.id};
    case 'openTab': return openTab();
    case 'closeTab': return closeTab(command.tabId);
    case 'closeTabs': return closeTabs();
    case 'submit': return submit(command);
    case 'followUp': return followUp(command);
    case 'status': {
      await verifyTab(command.tabId);
      const result = await page(command.tabId, 'status', {afterTurn: command.afterTurn});
      if (!result || typeof result !== 'object') fail('PAGE_ERROR', 'no status from page');
      return result;
    }
    case 'fetchImage': {
      await verifyTab(command.tabId);
      const result = await page(command.tabId, 'fetchImage');
      if (!result?.ok) fail('NO_IMAGE', 'no image found');
      return result;
    }
    default: fail('INVALID_COMMAND', 'unknown op');
  }
}

// ---- 輪詢本機工具 ----

async function postResult(base, headers, result) {
  const response = await fetch(base + '/result', {method: 'POST', headers,
    body: JSON.stringify(result), signal: AbortSignal.timeout(30000)});
  if (!response.ok && response.status !== 409) throw new Error('result');
}

export async function poll() {
  if (polling) return;
  polling = true;
  let stage = 'config';
  try {
    const configResponse = await fetch(chrome.runtime.getURL('local-config.json'), {cache: 'no-store'});
    if (!configResponse.ok) throw new Error('config');
    const config = await configResponse.json();
    const base = `http://127.0.0.1:${config.port}`;
    const headers = {'X-GIP-Token': config.token, 'X-GIP-Origin': chrome.runtime.getURL('').replace(/\/$/, ''),
      'Content-Type': 'application/json'};
    stage = 'connect';
    for (let index = 0; index < 3000; index++) {
      const saved = await chrome.storage.session.get('pendingResult');
      if (saved.pendingResult) {
        await postResult(base, headers, saved.pendingResult);
        await chrome.storage.session.remove('pendingResult');
      }
      const response = await fetch(base + '/poll', {headers, signal: AbortSignal.timeout(5000)});
      if (!response.ok) {
        const error = new Error(response.status === 403 ? '配對驗證被拒絕（HTTP 403）' : `本機工具回覆 HTTP ${response.status}`);
        error.code = response.status === 403 ? 'authentication_failed' : 'connection_failed';
        throw error;
      }
      await chrome.storage.local.set({connectionStatus: {state: 'connected', checkedAt: new Date().toISOString(),
        version: chrome.runtime.getManifest().version}});
      const {command} = await response.json();
      if (!command) { await sleep(500); continue; }
      let result;
      try { result = {id: command.id, ok: true, result: await dispatch(command)}; }
      catch (error) { result = {id: command.id, ok: false, code: error.code || 'EXTENSION_ERROR',
        error: error.code ? error.message : 'extension error'}; }
      if (DIRECT_OPS.has(command.op)) {
        await postResult(base, headers, result);
        continue;
      }
      try { await chrome.storage.session.set({pendingResult: result}); }
      catch { await postResult(base, headers, result); }
    }
  } catch (error) {
    const message = error instanceof TypeError ? 'Failed to fetch：無法連接本機工具，請確認工具已開啟。'
      : error.code ? error.message : stage === 'config' ? '無法讀取本機配對設定，請先執行一次工具再重新載入擴充功能。' : '本機連線中斷或逾時。';
    await chrome.storage.local.set({connectionStatus: {state: error.code || 'connection_failed', stage,
      message, checkedAt: new Date().toISOString(), version: chrome.runtime.getManifest().version}});
  } finally { polling = false; }
}

const installAlarm = () => chrome.alarms.create('gip-poll', {periodInMinutes: 0.5});
chrome.runtime.onInstalled.addListener(() => { installAlarm(); poll(); });
chrome.runtime.onStartup.addListener(() => { installAlarm(); poll(); });
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === 'gip-poll') poll(); });
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id === chrome.runtime.id && message?.type === 'connect') { poll(); respond({ok: true}); }
});
installAlarm();
