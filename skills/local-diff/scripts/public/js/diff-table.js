// 差分の表（縦に並べる表示と、左右に並べる表示）の HTML を作る。

import { EDITOR_NAME } from './editor.js';
import { esc } from './state.js';

// 1 行ぶんのコード。行の中で変わった範囲（w）があれば、そこだけ濃く塗る。
function lineHtml(l, hi, li) {
  let inner;
  if (l.w && l.w[1] > l.w[0]) {
    inner = `${esc(l.s.slice(0, l.w[0]))}<span class="wd">${esc(l.s.slice(l.w[0], l.w[1]))}</span>${esc(l.s.slice(l.w[1]))}`;
  } else inner = esc(l.s);
  return `<span class="tx" data-k="${hi}:${li}">${inner}</span>${l.noeol ? '<span class="noeol"></span>' : ''}`;
}

// 変更後の側の行番号。押すと「パス:行」をクリップボードに入れる。⌘（Ctrl）を押しながらだと、
// リポジトリのフォルダごとエディタで開いて、その行を表示する。
// 変更前の側の番号は、今のファイルの行とは対応しないので押せるようにしない。
function newNumCell(cls, l) {
  if (l.n == null) return `<td class="num${cls}" data-n=""></td>`;
  return `<td class="num go${cls}" data-n="${l.n}" title="クリックで「パス:${l.n}」をコピー／⌘ + クリックで ${EDITOR_NAME} で開く"></td>`;
}

export function unifiedHtml(f) {
  let h = '<table class="diff unified"><colgroup><col class="cn"><col class="cn"><col></colgroup><tbody>';
  f.hunks.forEach((hk, hi) => {
    h += `<tr class="hunk"><td class="num" colspan="2"></td><td class="code">${esc(hk.header)}</td></tr>`;
    hk.lines.forEach((l, li) => {
      const cls = l.t === '+' ? 'add' : l.t === '-' ? 'del' : 'ctx';
      h += `<tr class="${cls}"><td class="num" data-n="${l.o ?? ''}"></td>${newNumCell('', l)}<td class="code">${lineHtml(l, hi, li)}</td></tr>`;
    });
  });
  return `${h}</tbody></table>`;
}

// 左右に並べるときの行の組を作る。削除のかたまりと、直後の追加のかたまりを上から順に隣り合わせる。
function splitRows(hk) {
  const L = hk.lines;
  const rows = [];
  let i = 0;
  while (i < L.length) {
    if (L[i].t === ' ') {
      rows.push([i, i]);
      i++;
      continue;
    }
    const dels = [];
    const adds = [];
    while (i < L.length && L[i].t === '-') dels.push(i++);
    while (i < L.length && L[i].t === '+') adds.push(i++);
    for (let k = 0; k < Math.max(dels.length, adds.length); k++) rows.push([dels[k] ?? null, adds[k] ?? null]);
  }
  return rows;
}

export function splitHtml(f) {
  const cell = (hk, hi, li, side) => {
    if (li == null) return '<td class="num empty"></td><td class="code empty"></td>';
    const l = hk.lines[li];
    const cls = l.t === ' ' ? '' : ` ${side}`;
    const num = side === 'del' ? `<td class="num${cls}" data-n="${l.o}"></td>` : newNumCell(cls, l);
    return `${num}<td class="code${cls}">${lineHtml(l, hi, li)}</td>`;
  };
  let h = '<table class="diff split"><colgroup><col class="cn"><col><col class="cn"><col></colgroup><tbody>';
  f.hunks.forEach((hk, hi) => {
    h += `<tr class="hunk"><td class="num"></td><td class="code" colspan="3">${esc(hk.header)}</td></tr>`;
    for (const [a, b] of splitRows(hk)) h += `<tr>${cell(hk, hi, a, 'del')}${cell(hk, hi, b, 'add')}</tr>`;
  });
  return `${h}</tbody></table>`;
}

// 削除と追加が同じ行数で続くところは、上から順に「書き換え」とみなし、
// 行の先頭と末尾の共通部分を除いた範囲を「行の中で変わったところ」として覚えておく。
export function pairChangedLines(f) {
  if (f._paired) return;
  f._paired = true;
  for (const hk of f.hunks) {
    const L = hk.lines;
    let i = 0;
    while (i < L.length) {
      if (L[i].t !== '-') {
        i++;
        continue;
      }
      const d0 = i;
      while (i < L.length && L[i].t === '-') i++;
      const a0 = i;
      while (i < L.length && L[i].t === '+') i++;
      if (a0 - d0 !== i - a0) continue;
      for (let k = 0; k < a0 - d0; k++) markChangedRange(L[d0 + k], L[a0 + k]);
    }
  }
}

const isWordChar = (c) => c !== undefined && /[\w$]/.test(c);
function markChangedRange(a, b) {
  const x = a.s;
  const y = b.s;
  if (x.length > 2000 || y.length > 2000) return;
  const m = Math.min(x.length, y.length);
  let p = 0;
  while (p < m && x[p] === y[p]) p++;
  let q = 0;
  while (q < m - p && x[x.length - 1 - q] === y[y.length - 1 - q]) q++;
  // 単語の途中で色が切れないよう、境界を単語の端まで広げる。
  while (p > 0 && isWordChar(x[p - 1]) && (isWordChar(x[p]) || isWordChar(y[p]))) p--;
  while (q > 0 && isWordChar(x[x.length - q]) && (isWordChar(x[x.length - q - 1]) || isWordChar(y[y.length - q - 1]))) q--;
  // 共通部分がインデントくらいしかない行は、行全体が変わったものとして塗り分けない。
  const indent = x.length - x.trimStart().length;
  if (Math.max(0, p - indent) + q < 3) return;
  a.w = [p, x.length - q];
  b.w = [p, y.length - q];
}
