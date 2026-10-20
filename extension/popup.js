const status = document.getElementById('status');
const details = document.getElementById('details');
const version = chrome.runtime.getManifest().version;
document.getElementById('version').textContent = `已載入版本 ${version}`;

async function probe() {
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
  report.background = stored.connectionStatus || null;
  status.textContent = report.message;
  details.value = JSON.stringify(report, null, 2);
}
document.getElementById('connect').addEventListener('click', probe);
probe();
