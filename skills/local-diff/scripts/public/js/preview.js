// Markdown を整形して表示する（プレビュー）。

import { S, esc } from './state.js';

export const canPreview = (f) => /\.(md|mdx|markdown)$/i.test(f.path) && f.status !== 'deleted' && !f.binary && !f.note;

// Markdown を HTML に直す marked と、その HTML から危険な要素を取り除く DOMPurify。
// プレビューを初めて開いたときに CDN から読む。Markdown には生の HTML を書けるので、必ず取り除いてから表示する。
const MD_LIBS = [
  'https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js',
  'https://cdnjs.cloudflare.com/ajax/libs/dompurify/3.1.6/purify.min.js',
];
let mdLibs = null;
function loadMarkdownLibs() {
  if (!mdLibs) {
    mdLibs = Promise.all(
      MD_LIBS.map(
        (src) =>
          new Promise((resolve, reject) => {
            const s = document.createElement('script');
            s.src = src;
            s.onload = resolve;
            s.onerror = () => reject(new Error('表示に使うライブラリを読み込めませんでした。ネットワークにつながっているか確認してください。'));
            document.head.appendChild(s);
          }),
      ),
    ).catch((e) => {
      mdLibs = null; // 次に開いたときにもう一度試す
      throw e;
    });
  }
  return mdLibs;
}

export async function renderPreview(sec) {
  const f = sec._file;
  const body = sec._body;
  // 読み込みを待つあいだに差分が更新されたり、差分の表示に戻されたりする。最後に始めた読み込みだけを反映する。
  const ticket = (body._previewTicket = (body._previewTicket || 0) + 1);
  const current = () => body._previewTicket === ticket && S.preview.has(f.path);
  body.innerHTML = '<div class="notice">プレビューを読み込んでいます…</div>';
  try {
    await loadMarkdownLibs();
    const res = await fetch(`/api/file?${new URLSearchParams({ path: f.path, mode: S.data.mode })}`, { cache: 'no-store' });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || 'ファイルを読めませんでした。');
    const text = await res.text();
    if (!current()) return;
    body.innerHTML = `<div class="md-body">${markdownHtml(f, text)}</div>`;
    finishPreview(f, body);
  } catch (e) {
    if (current()) body.innerHTML = `<div class="notice">プレビューを表示できませんでした。${esc(e.message || '')}</div>`;
  }
}

// 変更後の Markdown を HTML に直す。見出し・段落・表などのかたまりごとに、
// 追加・変更された行を含むものへ印を付け、行が削除された場所には目印を挟む。
function markdownHtml(f, text) {
  const tokens = window.marked.lexer(text);
  const added = new Set(); // 追加・変更された行の、変更後のファイルでの行番号
  const removed = new Map(); // 行が削除された場所（直後の行の番号）→ 削除された行数
  // ファイルごと追加されたときは全部が新しいので、印を付けても意味がない。
  if (f.status !== 'added' && !f.untracked) {
    for (const hk of f.hunks) {
      const L = hk.lines;
      let lastNew = Number((hk.header.match(/\+(\d+)/) || [0, 0])[1]);
      let i = 0;
      while (i < L.length) {
        if (L[i].t !== '-') {
          if (L[i].t === '+') added.add(L[i].n);
          lastNew = L[i].n;
          i++;
          continue;
        }
        let count = 0;
        while (i < L.length && L[i].t === '-') {
          count++;
          i++;
        }
        // 直後に追加が続くのは書き換え。追加された側の印で示せるので、削除の目印は出さない。
        if (i < L.length && L[i].t === '+') continue;
        const at = i < L.length ? L[i].n : lastNew + 1;
        removed.set(at, (removed.get(at) || 0) + count);
      }
    }
  }
  const removedAt = [...removed.keys()].sort((a, b) => a - b);
  const marker = (n) => `<div class="md-removed">ここで ${n} 行が削除されました</div>`;
  const countNewlines = (s) => (s.match(/\n/g) || []).length;

  let html = '';
  let line = 1;
  let ri = 0;
  for (const t of tokens) {
    const start = line;
    const end = start + countNewlines(t.raw.replace(/\n+$/, ''));
    line = start + countNewlines(t.raw);
    while (ri < removedAt.length && removedAt[ri] <= end) html += marker(removed.get(removedAt[ri++]));
    if (t.type === 'space') continue;
    let changed = false;
    for (let n = start; n <= end && !changed; n++) changed = added.has(n);
    const one = [t];
    one.links = tokens.links; // 「[名前]: URL」形式のリンク定義は文書全体で共有されている
    html += `<div class="md-block${changed ? ' changed' : ''}">${window.marked.parser(one)}</div>`;
  }
  while (ri < removedAt.length) html += marker(removed.get(removedAt[ri++]));
  return window.DOMPurify.sanitize(html);
}

function normalizePath(p) {
  const out = [];
  for (const s of p.split('/')) {
    if (s === '..') out.pop();
    else if (s && s !== '.') out.push(s);
  }
  return out.join('/');
}

// HTML にした後の仕上げ。リポジトリ内の画像を表示できるようにし、リンクとコードの見た目を整える。
function finishPreview(f, body) {
  // 危険な要素（<script> など）だけでできていたかたまりは、取り除いた後に中身が空になる。枠だけ残さない。
  for (const block of body.querySelectorAll('.md-block')) {
    if (!block.firstElementChild && !block.textContent.trim()) block.remove();
  }
  const dir = f.path.slice(0, f.path.lastIndexOf('/') + 1);
  const isExternal = (u) => /^([a-z][a-z0-9+.-]*:|\/\/)/i.test(u);
  for (const img of body.querySelectorAll('img')) {
    const src = img.getAttribute('src') || '';
    if (!src || isExternal(src)) continue;
    let rel = src.split(/[?#]/)[0];
    try {
      rel = decodeURIComponent(rel);
    } catch {
      // 「%」をそのまま含むファイル名。書かれたとおりに使う
    }
    // 「/」始まりはリポジトリの先頭から、それ以外は Markdown のあるフォルダからのパスとして読む。
    const repoPath = rel.startsWith('/') ? normalizePath(rel) : normalizePath(dir + rel);
    img.src = `/api/raw?${new URLSearchParams({ path: repoPath })}`;
  }
  for (const a of body.querySelectorAll('a[href]')) {
    const href = a.getAttribute('href');
    if (/^(https?:|mailto:)/i.test(href)) {
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    } else {
      // リポジトリ内の別のファイルへのリンクは、この画面では開く先がない。押しても何も起きないようにする。
      a.removeAttribute('href');
      a.title = `${href}（プレビューでは開けません）`;
    }
  }
  if (window.hljs) {
    for (const code of body.querySelectorAll('pre code')) {
      const lang = (code.className.match(/language-([\w+#-]+)/) || [])[1];
      if (lang && window.hljs.getLanguage(lang)) window.hljs.highlightElement(code);
    }
  }
}
