// ローカル差分ビューアの画面の入口。
// サーバーの /api/diff から差分を取り、js/ にある各部品で描く。ボタンやキーの操作もここで受ける。

import { dlg, onCommitted } from './js/commit.js';
import { firstChangedLine, openInEditor } from './js/editor.js';
import { isOpen, renderBody, syncState } from './js/file-section.js';
import { refreshState, render } from './js/render.js';
import { markActive, scrollToFile, topSection } from './js/scroll.js';
import { $, S, esc, filesEl, isViewed, main, prefs, pruneViewed, savePrefs, sections, setViewed, store, treeEl } from './js/state.js';
import { loadHighlighter } from './js/syntax.js';
import { toast } from './js/toast.js';
import { matchesFilter, renderTree, treeOrder } from './js/tree.js';

// ---------------------------------------------------------------- 明暗

const darkQuery = window.matchMedia('(prefers-color-scheme: dark)');
function applyTheme() {
  const dark = prefs.theme === 'auto' ? darkQuery.matches : prefs.theme === 'dark';
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
}
darkQuery.addEventListener('change', applyTheme);

// ---------------------------------------------------------------- 通信

let seq = 0;
let loading = false;

function queryString() {
  return new URLSearchParams({
    mode: prefs.mode,
    base: S.base || '',
    ctx: prefs.ctx,
    ws: prefs.ws ? '1' : '0',
  }).toString();
}

// fresh: 条件を変えた直後の読み込み。先頭に戻して描き直す。
// そうでないときは定期的な取り直しで、内容が同じ（304）なら何もしない。
// manual: 「更新」ボタンで取り直したとき。内容が同じでも、確かめたことが分かるように時刻を出す。
async function load(fresh, manual) {
  const my = ++seq;
  const q = queryString();
  const headers = {};
  if (!fresh && S.etag && S.query === q) headers['If-None-Match'] = S.etag;
  loading = true;
  try {
    const res = await fetch(`/api/diff?${q}`, { headers, cache: 'no-store' });
    if (my !== seq) return;
    if (res.status === 304) {
      setStatus('ok', manual ? 'same' : false);
      return;
    }
    const data = await res.json();
    if (my !== seq) return;
    if (!res.ok) {
      showError(data.error || '差分を取得できませんでした');
      return;
    }
    S.etag = res.headers.get('ETag');
    S.query = q;
    data.files.sort(treeOrder);
    for (const f of data.files) f.lineCount = f.hunks.reduce((n, h) => n + h.lines.length, 0);
    const first = !S.data || fresh;
    S.data = data;
    render(first);
    setStatus('ok', true);
  } catch {
    if (my === seq) setStatus('err');
  } finally {
    if (my === seq) loading = false;
  }
}

function setStatus(kind, updated) {
  const el = $('#status');
  el.classList.toggle('err', kind === 'err');
  if (kind === 'err') {
    $('#status-text').textContent = 'サーバーに接続できません';
    return;
  }
  if (updated) {
    const at = new Date().toLocaleTimeString('ja-JP');
    $('#status-text').textContent = updated === 'same' ? `自動更新（${at} に確認、変更なし）` : `自動更新（${at} に反映）`;
    el.classList.remove('flash');
    void el.offsetWidth; // アニメーションをやり直すために一度レイアウトを確定させる
    el.classList.add('flash');
  } else if ($('#status-text').textContent === 'サーバーに接続できません') {
    $('#status-text').textContent = '自動更新';
  }
}

function showError(message) {
  $('#summary').innerHTML = '';
  filesEl.innerHTML = `<div class="error-state">${esc(message)}</div>`;
  sections.clear();
  treeEl.innerHTML = '';
}

// ---------------------------------------------------------------- 操作

$('#btn-refresh').addEventListener('click', () => load(false, true));
onCommitted(() => load(false));

filesEl.addEventListener('click', (e) => {
  // 行番号は、押すと「パス:行」をコピーする。⌘（Ctrl）を押しながらだと、見出しの「Zed で開く」と同じく、
  // リポジトリのフォルダごと Zed で開いてからその行を表示する。
  const num = e.target.closest('td.num.go');
  if (num) {
    const f = num.closest('.file')._file;
    if (e.metaKey || e.ctrlKey) openInEditor(f, num.dataset.n);
    else copyLineRef(num, `${f.path}:${num.dataset.n}`);
    return;
  }
  const src = e.target.closest('a.src');
  if (src) {
    // リンク先（ファイルだけを開く URL）には移動せず、サーバーに頼む。
    e.preventDefault();
    const file = src.closest('.file')._file;
    openInEditor(file, firstChangedLine(file));
    return;
  }
  const t = e.target.closest('[data-act]');
  if (!t) return;
  const sec = t.closest('.file');
  if (!sec) return;
  const f = sec._file;
  if (t.dataset.act === 'toggle') {
    S.open.set(f.path, !isOpen(f));
    refreshState(sec);
  } else if (t.dataset.act === 'copy') {
    navigator.clipboard?.writeText(f.path).then(() => {
      t.textContent = '✓';
      setTimeout(() => (t.textContent = '⧉'), 1200);
    });
  } else if (t.dataset.act === 'preview') {
    if (S.preview.has(f.path)) S.preview.delete(f.path);
    else S.preview.add(f.path);
    S.open.set(f.path, true); // 畳んだまま切り替えても何も見えないので、開く
    render(false);
  } else if (t.dataset.act === 'show-big') {
    S.forceBig.add(f.path);
    sec._body._rendered = false;
    renderBody(sec);
  }
});
// 「src/foo.ts:42」の形でクリップボードに入れ、押した行番号を一瞬光らせる。
async function copyLineRef(cell, ref) {
  let ok = false;
  try {
    await navigator.clipboard.writeText(ref);
    ok = true;
  } catch {
    // クリップボードへの書き込みを許していないブラウザ（埋め込みのブラウザなど）では、選択してコピーする昔の方法を使う。
    ok = copyBySelection(ref);
  }
  if (!ok) {
    toast(`クリップボードに書き込めませんでした: ${ref}`, 5000);
    return;
  }
  toast(`コピーしました: ${ref}`, 2000);
  cell.classList.remove('copied');
  void cell.offsetWidth; // アニメーションをやり直すために一度レイアウトを確定させる
  cell.classList.add('copied');
}

function copyBySelection(text) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
  document.body.append(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  ta.remove();
  return ok;
}

filesEl.addEventListener('change', (e) => {
  if (e.target.dataset.act !== 'viewed') return;
  const sec = e.target.closest('.file');
  setViewed(sec._file, e.target.checked);
  S.open.delete(sec._file.path); // 確認済みにしたら畳み、外したら開く（既定の動き）に戻す
  refreshState(sec);
});

$('#summary').addEventListener('click', (e) => {
  const act = e.target.dataset?.act;
  if (act !== 'collapse-all' && act !== 'expand-all') return;
  for (const f of S.data.files) S.open.set(f.path, act === 'expand-all');
  for (const sec of sections.values()) syncState(sec);
  main.scrollTop = 0;
  markActive();
});

treeEl.addEventListener('click', (e) => {
  const a = e.target.closest('a.item');
  if (!a) return;
  e.preventDefault();
  scrollToFile(a.dataset.path);
});
// <details> の開閉イベントは親に伝わらないので、キャプチャで受ける。
treeEl.addEventListener(
  'toggle',
  (e) => {
    const dir = e.target.dataset?.dir;
    if (!dir) return;
    if (e.target.open) S.closedDirs.delete(dir);
    else S.closedDirs.add(dir);
  },
  true,
);

$('#filter').addEventListener('input', (e) => {
  S.filter = e.target.value.trim().toLowerCase();
  for (const sec of sections.values()) sec.hidden = !matchesFilter(sec._file);
  renderTree();
});

$('#mode').addEventListener('click', (e) => {
  const m = e.target.dataset?.mode;
  if (!m || m === prefs.mode) return;
  prefs.mode = m;
  savePrefs();
  load(true);
});
$('#view').addEventListener('click', (e) => {
  const v = e.target.dataset?.view;
  if (!v || v === prefs.view) return;
  prefs.view = v;
  savePrefs();
  if (S.data) render(false);
});
$('#compare').addEventListener('change', (e) => {
  if (e.target.id !== 'base') return;
  S.base = e.target.value;
  store.set(`ldiff:base:${S.refs.root}`, S.base);
  load(true);
});
$('#ctx').addEventListener('change', (e) => {
  prefs.ctx = e.target.value;
  savePrefs();
  load(false);
});
$('#ws').addEventListener('change', (e) => {
  prefs.ws = e.target.checked;
  savePrefs();
  load(false);
});
$('#btn-sidebar').addEventListener('click', () => {
  prefs.sidebar = !prefs.sidebar;
  savePrefs();
  document.body.classList.toggle('no-sidebar', !prefs.sidebar);
});
$('#btn-theme').addEventListener('click', () => {
  prefs.theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  savePrefs();
  applyTheme();
});

let ticking = false;
main.addEventListener('scroll', () => {
  if (ticking) return;
  ticking = true;
  requestAnimationFrame(() => {
    ticking = false;
    markActive();
  });
});

// j / k で次・前のファイルへ、v でいま先頭にあるファイルの確認済みを切り替える。
document.addEventListener('keydown', (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  if (!S.data || dlg.open || !['j', 'k', 'v'].includes(e.key)) return;
  const visible = S.data.files.filter((f) => !sections.get(f.path)?.hidden);
  const cur = topSection();
  const i = cur ? visible.indexOf(cur.sec._file) : -1;
  if (e.key === 'v' && cur) {
    setViewed(cur.sec._file, !isViewed(cur.sec._file));
    S.open.delete(cur.sec._file.path);
    refreshState(cur.sec);
  } else if (e.key === 'j' && visible[i + 1]) scrollToFile(visible[i + 1].path);
  else if (e.key === 'k') {
    // 見出しより下まで読み進めているときは、まず今のファイルの先頭に戻る。
    if (cur && cur.offset < -4) scrollToFile(cur.sec._file.path);
    else if (visible[i - 1]) scrollToFile(visible[i - 1].path);
  }
});

// ---------------------------------------------------------------- 起動

async function init() {
  // URL で比べる範囲を指定できる（例: /?mode=uncommitted）。リンクを渡す側が、見てほしい範囲を選べるようにするため。
  const params = new URLSearchParams(location.search);
  if (['unpushed', 'branch', 'uncommitted', 'staged'].includes(params.get('mode'))) prefs.mode = params.get('mode');
  applyTheme();
  document.body.classList.toggle('no-sidebar', !prefs.sidebar);
  $('#ctx').value = prefs.ctx;
  $('#ws').checked = prefs.ws;
  try {
    const res = await fetch('/api/refs', { cache: 'no-store' });
    S.refs = await res.json();
    if (!res.ok) throw new Error(S.refs.error);
  } catch (e) {
    showError(`リポジトリの情報を取得できませんでした。\n${e.message || ''}`);
    setStatus('err');
    return;
  }
  // 比較元は URL でも指定できる（例: /?mode=branch&base=abc1234）。ブランチ名のほか、コミットのハッシュも使える。
  // 「この作業を始める前のコミット」と比べるリンクを渡せるようにするため。
  const saved = store.get(`ldiff:base:${S.refs.root}`, null);
  S.base = params.get('base') || (S.refs.branches.includes(saved) ? saved : S.refs.defaultBase);
  S.viewed = store.get(`ldiff:viewed:${S.refs.root}`, {});
  pruneViewed();
  loadHighlighter();
  await load(true);
  // 画面を見ているあいだだけ、数秒おきに取り直す。エディタで保存した変更がそのまま反映される。
  setInterval(() => {
    if (!document.hidden && !loading) load(false);
  }, 2500);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !loading) load(false);
  });
}

init();
