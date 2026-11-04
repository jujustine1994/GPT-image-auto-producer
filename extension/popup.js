const status = document.getElementById('status');
const details = document.getElementById('details');
const version = chrome.runtime.getManifest().version;
let probeId = 0;
document.getElementById('version').textContent = `已載入版本 ${version}`;

async function probe() {
  const id = ++probeId;
  const report = {version, checkedAt: new Date().toISOString()};
  status.textContent = '正在測試本機連線…';
  let stage = 'config';
  try {
    const response = await fetch(chrome.runtime.getURL('local-config.json'), {cache: 'no-store'});
    if (!response.ok) throw new Error('讀不到本機配對設定：請先雙擊啟動器執行一次工具，再到 chrome://extensions 按「重新載入」。');
    const config = await response.json();
    stage = 'connect';
    const health = await fetch(`http://127.0.0.1:${config.port}/health`, {
      headers: {'X-GIP-Token': config.token, 'X-GIP-Origin': chrome.runtime.getURL('').replace(/\/$/, '')},
      signal: AbortSignal.timeout(5000)});
    report.httpStatus = health.status;
    if (!health.ok) throw new Error(health.status === 403 ? '配對驗證被拒絕，請把診斷文字交給維護者。' : `本機工具回覆 HTTP ${health.status}。`);
    stage = 'worker';
    await chrome.runtime.sendMessage({type: 'connect'});
    report.state = 'connected';
    report.message = '已連線，可以回工具視窗按「開始」。';
  } catch (error) {
    report.state = 'error';
    report.stage = stage;
    report.message = error instanceof TypeError ? '連不到本機工具：請確認已雙擊啟動器、工具視窗開著。' : error.message;
  }
  const stored = await chrome.storage.local.get('connectionStatus');
  if (id !== probeId) return;
  report.background = stored.connectionStatus || null;
  status.textContent = report.message;
  details.value = JSON.stringify(report, null, 2);
}
// Native Messaging host (install_native_host.ps1) opens the desktop window; it never starts a task.
const openStatus = document.getElementById('openStatus');
const openButton = document.getElementById('open');
openButton.addEventListener('click', async () => {
  ++probeId;
  openButton.disabled = true;
  openStatus.textContent = '正在開啟並自動連線…';
  status.textContent = '等待工具啟動，最多 45 秒…';
  try {
    const reply = await chrome.runtime.sendMessage({type: 'open'});
    if (reply?.ok) {
      openStatus.textContent = reply.result === 'focused' ? '工具視窗已經開著，已切到前面。' : '已開啟工具視窗。';
      if (reply.connected) await probe();
      else status.textContent = '自動連線逾時，請確認工具視窗已開啟，再按「立即連接」。';
    } else {
      openStatus.textContent = reply?.code === 'NATIVE_OPEN_FAILED'
        ? '尚未安裝開啟功能：請執行一次 install_native_host.ps1，或直接雙擊啟動器。'
        : '開啟失敗，請直接雙擊啟動器。';
      status.textContent = '尚未連線。';
    }
  } catch {
    openStatus.textContent = '無法聯絡擴充功能背景程式，請重新載入擴充功能後再試。';
    status.textContent = '尚未連線。';
  } finally { openButton.disabled = false; }
});
document.getElementById('connect').addEventListener('click', probe);
probe();
