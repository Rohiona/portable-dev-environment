// 差分の表のコードに色を付ける。

import { main } from './state.js';

const EXT_LANG = {
  js: 'javascript', mjs: 'javascript', cjs: 'javascript', jsx: 'javascript',
  ts: 'typescript', tsx: 'typescript', mts: 'typescript', cts: 'typescript',
  vue: 'xml', svelte: 'xml', html: 'xml', htm: 'xml', xml: 'xml', svg: 'xml', plist: 'xml',
  css: 'css', scss: 'scss', less: 'less', json: 'json', jsonc: 'json', md: 'markdown', mdx: 'markdown',
  yml: 'yaml', yaml: 'yaml', toml: 'ini', ini: 'ini', py: 'python', rb: 'ruby', go: 'go', rs: 'rust',
  java: 'java', kt: 'kotlin', kts: 'kotlin', swift: 'swift', php: 'php', c: 'c', h: 'c', cc: 'cpp',
  cpp: 'cpp', hpp: 'cpp', cs: 'csharp', sh: 'bash', bash: 'bash', zsh: 'bash', sql: 'sql',
  graphql: 'graphql', gql: 'graphql', lua: 'lua', pl: 'perl', r: 'r', m: 'objectivec', mm: 'objectivec',
  diff: 'diff', patch: 'diff', mk: 'makefile',
};
const NAME_LANG = { makefile: 'makefile', gemfile: 'ruby', rakefile: 'ruby', dockerfile: 'dockerfile' };

function langOf(f) {
  const name = f.path.slice(f.path.lastIndexOf('/') + 1).toLowerCase();
  const lang = NAME_LANG[name] || EXT_LANG[name.slice(name.lastIndexOf('.') + 1)];
  return lang && window.hljs && window.hljs.getLanguage(lang) ? lang : null;
}

// 色付けした HTML を行ごとに分ける。複数行にまたがる <span>（ブロックコメントなど）は、
// 行の終わりで閉じて次の行の頭で開き直す。
function splitHighlighted(html) {
  const out = [];
  const open = [];
  let cur = '';
  const re = /<span[^>]*>|<\/span>|\n|[^<\n]+/g;
  let m;
  while ((m = re.exec(html))) {
    const t = m[0];
    if (t === '\n') {
      out.push(cur + '</span>'.repeat(open.length));
      cur = open.join('');
    } else if (t === '</span>') {
      open.pop();
      cur += t;
    } else if (t[0] === '<') {
      open.push(t);
      cur += t;
    } else cur += t;
  }
  out.push(cur + '</span>'.repeat(open.length));
  return out;
}

// 色付け済みの要素の中で、文字の位置 s〜e を <span class="wd"> で囲む。
function wrapRange(el, s, e) {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const hits = [];
  let pos = 0;
  while (walker.nextNode() && pos < e) {
    const node = walker.currentNode;
    const from = Math.max(s, pos);
    const to = Math.min(e, pos + node.data.length);
    if (from < to) hits.push([node, from - pos, to - pos]);
    pos += node.data.length;
  }
  for (const [node, from, to] of hits) {
    let t = node;
    if (from > 0) t = t.splitText(from);
    if (to - from < t.data.length) t.splitText(to - from);
    const span = document.createElement('span');
    span.className = 'wd';
    t.replaceWith(span);
    span.appendChild(t);
  }
}

// 1 行ずつ色付けすると、複数行にまたがる構文（コメントや文字列）が崩れる。
// そこでハンクごとに「変更前の並び」と「変更後の並び」をそれぞれまとめて色付けし、行に戻す。
function highlightSection(sec) {
  const f = sec._file;
  const body = sec._body;
  if (!body._rendered || body._highlighted || !body.querySelector('table.diff')) return;
  const lang = langOf(f);
  if (!lang || f.lineCount > 8000) return;
  body._highlighted = true;
  const cells = new Map();
  for (const el of body.querySelectorAll('.tx')) {
    if (!cells.has(el.dataset.k)) cells.set(el.dataset.k, []);
    cells.get(el.dataset.k).push(el);
  }
  f.hunks.forEach((hk, hi) => {
    for (const side of ['old', 'new']) {
      const idx = [];
      hk.lines.forEach((l, li) => {
        if (side === 'old' ? l.t !== '+' : l.t !== '-') idx.push(li);
      });
      if (!idx.length) continue;
      let out;
      try {
        const src = idx.map((li) => hk.lines[li].s).join('\n');
        out = splitHighlighted(window.hljs.highlight(src, { language: lang, ignoreIllegals: true }).value);
      } catch {
        continue; // 色付けに失敗したハンクは、色なしのまま残す
      }
      idx.forEach((li, n) => {
        const l = hk.lines[li];
        // 変わっていない行は両方の並びに入るので、変更後の並びの結果だけを使う。
        if (side === 'old' && l.t !== '-') return;
        for (const el of cells.get(`${hi}:${li}`) || []) {
          el.innerHTML = out[n] ?? '';
          if (l.w && l.w[1] > l.w[0]) wrapRange(el, l.w[0], l.w[1]);
        }
      });
    }
  });
}

// 画面に入ったファイルから順に色付けする。1 回の処理が長引いて操作を止めないよう、1 件ずつ間を空ける。
export const onScreen = new Set();
const queue = [];
let draining = false;
export function queueHighlight(sec) {
  if (!window.hljs || queue.includes(sec)) return;
  queue.push(sec);
  if (draining) return;
  draining = true;
  const step = () => {
    const next = queue.shift();
    if (!next) {
      draining = false;
      return;
    }
    if (next.isConnected) highlightSection(next);
    setTimeout(step, 0);
  };
  setTimeout(step, 0);
}
export const highlightWatcher = new IntersectionObserver(
  (entries) => {
    for (const e of entries) {
      if (e.isIntersecting) {
        onScreen.add(e.target);
        queueHighlight(e.target);
      } else onScreen.delete(e.target);
    }
  },
  { root: main, rootMargin: '600px 0px' },
);

// 色付けのライブラリは外部の CDN から読む。読めない環境（オフラインなど）では色なしで表示する。
export function loadHighlighter() {
  const s = document.createElement('script');
  s.src = 'https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js';
  s.onload = () => {
    for (const sec of onScreen) queueHighlight(sec);
  };
  document.head.appendChild(s);
}
