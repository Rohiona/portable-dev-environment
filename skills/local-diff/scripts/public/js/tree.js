// 左側のファイルの木。

import { markActive } from './scroll.js';
import { S, STATUS_LETTER, esc, isViewed, treeEl } from './state.js';

// ---------------------------------------------------------------- 並び順

// フォルダを先、ファイルを後に並べる。左の木と右の一覧を同じ順にするため。
export function treeOrder(a, b) {
  const x = a.path.split('/');
  const y = b.path.split('/');
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    const xDir = i < x.length - 1;
    const yDir = i < y.length - 1;
    if (xDir !== yDir) return xDir ? -1 : 1;
    if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
  }
  return x.length - y.length;
}

// ---------------------------------------------------------------- ファイルの木

export const matchesFilter = (f) => !S.filter || f.path.toLowerCase().includes(S.filter);

export function renderTree() {
  const files = S.data.files.filter(matchesFilter);
  if (!files.length) {
    treeEl.innerHTML = `<div class="none">${S.data.files.length ? '当てはまるファイルがありません' : '変更されたファイルはありません'}</div>`;
    return;
  }
  const root = { dirs: new Map(), files: [] };
  for (const f of files) {
    const parts = f.path.split('/');
    let node = root;
    let full = '';
    for (const p of parts.slice(0, -1)) {
      full += `${p}/`;
      if (!node.dirs.has(p)) node.dirs.set(p, { name: p, full, dirs: new Map(), files: [] });
      node = node.dirs.get(p);
    }
    node.files.push({ name: parts[parts.length - 1], f });
  }
  treeEl.innerHTML = treeHtml(root);
  markActive();
}

function treeHtml(node) {
  let h = '';
  for (let d of node.dirs.values()) {
    // 中にフォルダが 1 つだけ続くあいだは、1 行にまとめて「a/b/c」と出す。
    let name = d.name;
    while (d.dirs.size === 1 && d.files.length === 0) {
      d = d.dirs.values().next().value;
      name += `/${d.name}`;
    }
    h += `<details${S.closedDirs.has(d.full) ? '' : ' open'} data-dir="${esc(d.full)}"><summary title="${esc(d.full)}">${esc(name)}</summary><div class="kids">${treeHtml(d)}</div></details>`;
  }
  for (const x of node.files) {
    h += `<a class="item${isViewed(x.f) ? ' viewed' : ''}" href="#" data-path="${esc(x.f.path)}" title="${esc(x.f.path)}"><span class="st st-${x.f.status}">${STATUS_LETTER[x.f.status] || 'M'}</span><span class="nm">${esc(x.name)}</span><span class="ck">✓</span></a>`;
  }
  return h;
}
