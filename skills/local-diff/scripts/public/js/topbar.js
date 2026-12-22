// 上のバーの比較元の表示と、ファイル一覧の上のまとめの行。

import { $, S, esc, isViewed, prefs } from './state.js';

export function renderCompare() {
  const d = S.data;
  const el = $('#compare');
  const head = d.branch || (d.head ? `${d.head}（ブランチなし）` : 'コミットなし');
  if (d.mode === 'branch') {
    const list = S.refs.branches.includes(d.base) ? S.refs.branches : [d.base, ...S.refs.branches];
    el.innerHTML =
      `<select id="base" title="比較元のブランチ">${list
        .map((b) => `<option${b === d.base ? ' selected' : ''}>${esc(b)}</option>`)
        .join('')}</select><span>←</span><span class="ref" title="${esc(head)}">${esc(head)}</span>`;
  } else if (d.mode === 'unpushed') {
    // push 先があればその最後に push した状態と、なければ（一度も push していないブランチ）既定の比較元と比べている。
    const from = d.hasUpstream ? `${d.base}（push 済み）` : `${d.base}（このブランチは未 push）`;
    el.innerHTML = `<span class="ref" title="${esc(from)}">${esc(from)}</span><span>←</span><span class="ref" title="${esc(head)}">${esc(head)}</span>`;
  } else {
    const to = d.mode === 'staged' ? 'ステージ済みの変更' : '作業中のファイル';
    el.innerHTML = `<span class="ref">最後のコミット${d.head ? ` ${esc(d.head)}` : ''}</span><span>←</span><span class="ref">${to}</span>`;
  }
  $('#repo-name').textContent = d.repo;
  $('#repo-name').title = d.root; // ワークツリーのときに、どのフォルダを見ているか分かるように
  document.title = `${d.repo} の差分`;
  for (const b of $('#mode').children) b.classList.toggle('on', b.dataset.mode === d.mode);
  for (const b of $('#view').children) b.classList.toggle('on', b.dataset.view === prefs.view);
}

export function renderSummary() {
  const d = S.data;
  const t = d.totals;
  const done = d.files.filter(isViewed).length;
  let what = '';
  if (d.mode === 'branch' || d.mode === 'unpushed') {
    const commits = d.commits.length
      ? `<details><summary>コミット ${d.commits.length} 件</summary><div class="commits">${d.commits
          .map(
            (c) =>
              `<div><code class="sha">${esc(c.sha)}</code><span class="sub" title="${esc(c.subject)}">${esc(c.subject)}</span><span class="meta">${esc(c.author)}・${esc(c.when)}</span></div>`,
          )
          .join('')}</div></details>`
      : '<span>コミット 0 件</span>';
    // 比較元がブランチでなくコミットのときは「分岐」とは言わない。
    let from;
    if (d.mode === 'unpushed') {
      from = d.hasUpstream
        ? `まだ push していない変更（${d.base} より後）`
        : `このブランチはまだ push していないので、${d.base} から分岐した後の変更すべて`;
    } else if (S.refs.branches.includes(d.base)) from = `${d.base} から分岐した後の変更`;
    else from = `コミット ${d.base} より後の変更`;
    what = `<span class="what">${esc(from)}：</span>${commits}<span class="what">と、まだコミットしていない変更</span>`;
  } else if (d.mode === 'uncommitted') {
    what = '<span class="what">最後のコミットから後の変更（ステージ済みと未追跡のファイルを含む）</span>';
  } else {
    what = '<span class="what">git add した変更だけ</span>';
  }
  const omitted = d.untrackedOmitted
    ? `<span class="what">未追跡ファイルが多いため ${d.untrackedOmitted} 件を省いています</span>`
    : '';
  $('#summary').innerHTML =
    `<span class="lead">${t.files} ファイル</span>` +
    `<span class="mono"><span class="add">+${t.additions}</span> <span class="del">−${t.deletions}</span></span>` +
    what +
    omitted +
    '<span class="spacer"></span>' +
    (t.files
      ? `<span class="progress">確認済み ${done} / ${t.files}<span class="bar"><i style="width:${(done / t.files) * 100}%"></i></span></span>` +
        '<button class="link-btn" data-act="collapse-all">すべて畳む</button><button class="link-btn" data-act="expand-all">すべて開く</button>'
      : '');
}
