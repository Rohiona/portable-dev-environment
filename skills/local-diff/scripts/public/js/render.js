// 受け取った差分を画面全体に反映する。

import { renderCommitButton } from './commit.js';
import { createSection, fillHead, syncState } from './file-section.js';
import { markActive, topSection } from './scroll.js';
import { S, filesEl, main, prefs, sections } from './state.js';
import { highlightWatcher, onScreen } from './syntax.js';
import { renderCompare, renderSummary } from './topbar.js';
import { renderTree } from './tree.js';

export function render(first) {
  const d = S.data;
  // 自動更新で描き直すときに、いま読んでいる場所がずれないよう、先頭に見えているファイルを覚えておく。
  const anchor = first ? null : topSection();

  renderCompare();
  renderSummary();
  renderTree();
  renderCommitButton();

  const keep = new Set();
  const order = [];
  for (const f of d.files) {
    let sec = sections.get(f.path);
    if (!sec) {
      sec = createSection();
      sections.set(f.path, sec);
    }
    sec._file = f;
    // 内容か表示の形が変わったファイルだけ中身を作り直す。変わっていないものは今の表示を使い回す。
    const sig = `${f.rev}|${prefs.view}|${S.preview.has(f.path) ? 'preview' : 'diff'}`;
    if (sec._sig !== sig) {
      sec._sig = sig;
      sec._body._rendered = false;
      sec._body.innerHTML = '';
      fillHead(sec);
    }
    syncState(sec);
    keep.add(f.path);
    order.push(sec);
  }
  for (const [p, sec] of sections) {
    if (keep.has(p)) continue;
    highlightWatcher.unobserve(sec);
    onScreen.delete(sec);
    sections.delete(p);
    S.open.delete(p);
    S.preview.delete(p);
  }

  if (!order.length) {
    // 開いた直後から差分が 0 件のときも案内を出す。並びが同じかどうかでは判断できない（どちらも空なので同じになる）。
    if (!filesEl.querySelector('.empty-state')) {
      filesEl.innerHTML =
        '<div class="empty-state"><h2>差分はありません</h2><div>上の「push 前／未コミット／ステージ済み／ブランチと比較」で、比べる範囲を変えられます。</div></div>';
    }
  } else {
    const same = filesEl.children.length === order.length && order.every((s, i) => filesEl.children[i] === s);
    if (!same) filesEl.replaceChildren(...order);
  }

  if (first) main.scrollTop = 0;
  else if (anchor && anchor.sec.isConnected) {
    const top = main.getBoundingClientRect().top;
    main.scrollTop += anchor.sec.getBoundingClientRect().top - top - anchor.offset;
  }
  markActive();
}

// 開閉や確認済みを切り替えた後は、差分そのものは同じなので、状態だけを反映する。
export function refreshState(sec) {
  syncState(sec);
  renderSummary();
  renderTree();
  // 長いファイルの途中で畳むと、見出しが画面の上に消える。見出しが見える位置まで戻す。
  const top = main.getBoundingClientRect().top;
  const r = sec.getBoundingClientRect();
  if (r.top < top) main.scrollTop += r.top - top;
}
