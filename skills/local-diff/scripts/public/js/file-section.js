// ファイルごとの枠（見出しと、差分かプレビューの中身）。

import { pairChangedLines, splitHtml, unifiedHtml } from './diff-table.js';
import { EDITOR_NAME, editorUrl, firstChangedLine } from './editor.js';
import { canPreview, renderPreview } from './preview.js';
import { $, BIG_LINES, GENERATED, S, STATUS_LABEL, STATUS_LETTER, esc, isViewed, prefs } from './state.js';
import { highlightWatcher, onScreen, queueHighlight } from './syntax.js';
import { matchesFilter } from './tree.js';

const isBig = (f) => f.lineCount > BIG_LINES || GENERATED.test(f.path);
export const isOpen = (f) => (S.open.has(f.path) ? S.open.get(f.path) : !isViewed(f));

export function createSection() {
  const sec = document.createElement('section');
  sec.className = 'file';
  sec.innerHTML =
    '<div class="file-head">' +
    '<button class="chev" data-act="toggle" title="開く／畳む" aria-label="開く／畳む">▾</button>' +
    '<span class="st"></span><span class="path"></span>' +
    '<button class="copy" data-act="copy" title="パスをコピー" aria-label="パスをコピー">⧉</button>' +
    '<span class="tags"></span><span class="stat"></span>' +
    // アイコンだけでは何のボタンか分からないので、エディタの名前を添える。
    `<a class="src"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5.5 4l-4 4 4 4M10.5 4l4 4-4 4"/></svg>${EDITOR_NAME} で開く</a>` +
    '<button class="pv-btn" data-act="preview" hidden></button>' +
    '<label class="viewed-ctl"><input type="checkbox" data-act="viewed"> 確認済み</label>' +
    '</div><div class="file-body"></div>';
  sec._body = sec.lastElementChild;
  highlightWatcher.observe(sec);
  return sec;
}

export function fillHead(sec) {
  const f = sec._file;
  const st = $('.st', sec);
  st.className = `st st-${f.status}`;
  st.textContent = STATUS_LETTER[f.status] || 'M';
  st.title = STATUS_LABEL[f.status] || '';
  const cut = f.path.lastIndexOf('/') + 1;
  $('.path', sec).innerHTML =
    (f.oldPath ? `<span class="old">${esc(f.oldPath)}</span> → ` : '') +
    `<span class="dir">${esc(f.path.slice(0, cut))}</span>${esc(f.path.slice(cut))}`;
  const tags = [];
  if (f.untracked) tags.push('未追跡');
  if (f.binary) tags.push('バイナリ');
  if (f.oldMode && f.newMode) tags.push(`権限 ${f.oldMode} → ${f.newMode}`);
  $('.tags', sec).innerHTML = tags.map((t) => `<span class="tag">${esc(t)}</span>`).join(' ');
  // エディタで開くボタン。削除されたファイルは手元にないので出さない。
  // 押したときの動きは app.js にある。リンク先は、それが使えないときの代わり（ファイルだけを開く URL）。
  const src = $('.src', sec);
  const line = firstChangedLine(f);
  src.hidden = f.status === 'deleted';
  src.href = editorUrl(f, line);
  src.title = `このリポジトリのフォルダを ${EDITOR_NAME} で開き、${line ? `最初に変更のある ${line} 行目` : 'このファイル'}を表示する`;
  const pv = $('.pv-btn', sec);
  const previewing = S.preview.has(f.path);
  pv.hidden = !canPreview(f);
  pv.textContent = previewing ? '差分に戻す' : 'プレビュー';
  pv.title = previewing ? '行ごとの差分に戻す' : 'Markdown を整形して表示する';
  pv.classList.toggle('on', previewing);
  // 追加と削除の割合を 5 つの四角で示す。
  const total = f.additions + f.deletions;
  let a = total ? Math.round((f.additions / total) * 5) : 0;
  if (total && f.additions && a === 0) a = 1;
  if (total && f.deletions && a === 5) a = 4;
  let blocks = '';
  for (let i = 0; i < 5; i++) blocks += `<i class="${!total ? '' : i < a ? 'a' : 'd'}"></i>`;
  $('.stat', sec).innerHTML =
    `<span class="add">+${f.additions}</span> <span class="del">−${f.deletions}</span><span class="blocks">${blocks}</span>`;
}

// 確認済みかどうかと、開閉の状態を表示に反映する。開いているのに中身がまだなら描く。
export function syncState(sec) {
  const f = sec._file;
  const viewed = isViewed(f);
  const open = isOpen(f);
  sec.classList.toggle('viewed', viewed);
  sec.classList.toggle('collapsed', !open);
  $('input[data-act="viewed"]', sec).checked = viewed;
  sec.hidden = !matchesFilter(f);
  if (open) renderBody(sec);
}

export function renderBody(sec) {
  const f = sec._file;
  const body = sec._body;
  if (body._rendered) return;
  body._rendered = true;
  body._highlighted = false;
  if (f.note) body.innerHTML = `<div class="notice">${esc(f.note)}</div>`;
  else if (f.binary) body.innerHTML = '<div class="notice">バイナリファイルのため、中身は表示しません。</div>';
  else if (S.preview.has(f.path) && canPreview(f)) renderPreview(sec);
  else if (!f.hunks.length) {
    let msg = '中身の変更はありません。';
    if (f.status === 'renamed') msg = '名前だけが変わりました。中身は同じです。';
    else if (f.status === 'added') msg = '空のファイルが追加されました。';
    else if (f.status === 'deleted') msg = '空のファイルが削除されました。';
    else if (f.oldMode && f.newMode) msg = 'ファイルの権限だけが変わりました。';
    body.innerHTML = `<div class="notice">${msg}</div>`;
  } else if (isBig(f) && !S.forceBig.has(f.path)) {
    const why = GENERATED.test(f.path) ? '自動生成されるファイルのため' : '差分が大きいため';
    body.innerHTML = `<div class="notice">${why}、最初は畳んでいます（${f.lineCount} 行）。 <button class="link-btn" data-act="show-big">表示する</button></div>`;
  } else {
    pairChangedLines(f);
    body.innerHTML = prefs.view === 'split' ? splitHtml(f) : unifiedHtml(f);
    if (onScreen.has(sec)) queueHighlight(sec);
  }
}
