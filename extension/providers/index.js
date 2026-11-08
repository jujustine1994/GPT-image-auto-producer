// 生圖站台註冊表：每個 LLM 一個獨立模組，worker.js 只透過這裡取得站台設定。
// 新增站台＝新增 providers/<名稱>.js（匯出 BASE、CONFIG、pageCommand、FLAGS）並在這裡註冊。
import * as chatgpt from './chatgpt.js';
import * as gemini from './gemini.js';
import * as grok from './grok.js';

export const DEFAULT_PROVIDER = 'gpt';

export const PROVIDERS = {
  gpt: chatgpt,
  gemini,
  grok,
};

export const startUrl = provider => provider.BASE + (provider.START_PATH || '/');

export function providerOf(name) {
  return PROVIDERS[name] || PROVIDERS[DEFAULT_PROVIDER];
}
