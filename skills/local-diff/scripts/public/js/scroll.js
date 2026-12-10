// いま読んでいるファイルの判定と、ファイルへの移動。

import { S, main, sections, treeEl } from './state.js';

export function topSection() {
  const top = main.getBoundingClientRect().top;
  for (const f of S.data?.files || []) {
    const sec = sections.get(f.path);
    if (!sec || sec.hidden) continue;
    const r = sec.getBoundingClientRect();
    if (r.bottom > top + 4) return { sec, offset: r.top - top };
  }
  return null;
}

export function markActive() {
  const cur = S.data ? topSection() : null;
  const path = cur ? cur.sec._file.path : null;
  for (const a of treeEl.querySelectorAll('a.item')) a.classList.toggle('active', a.dataset.path === path);
}

export function scrollToFile(path) {
  const sec = sections.get(path);
  if (!sec || sec.hidden) return;
  main.scrollTop += sec.getBoundingClientRect().top - main.getBoundingClientRect().top;
  markActive();
}
