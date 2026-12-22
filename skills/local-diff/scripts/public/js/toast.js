// 画面の下に、しばらくのあいだ出す短い知らせ。

import { $ } from './state.js';

let timer = 0;
// ms: 出しておく時間。コピーしたときのような軽い知らせは短くする。
export function toast(message, ms = 8000) {
  const el = $('#toast');
  el.textContent = message;
  el.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (el.hidden = true), ms);
}
