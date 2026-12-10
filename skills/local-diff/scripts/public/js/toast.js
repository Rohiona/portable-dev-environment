// 画面の下に、しばらくのあいだ出す短い知らせ。

import { $ } from './state.js';

let timer = 0;
export function toast(message) {
  const el = $('#toast');
  el.textContent = message;
  el.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (el.hidden = true), 8000);
}
