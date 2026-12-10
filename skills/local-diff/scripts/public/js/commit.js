// コミットの画面。まだコミットしていないファイルを選んで、サーバーにコミットを頼む。

import { $, S, STATUS_LABEL, STATUS_LETTER, esc, isViewed } from './state.js';
import { toast } from './toast.js';

// コミットが済んだ後に呼ぶ処理。差分を取り直す処理は app.js にあるので、そこから渡してもらう。
let afterCommit = () => {};
export function onCommitted(fn) {
  afterCommit = fn;
}

// コミットの画面には、まだコミットしていない変更のあるファイルを並べる。
// 最初は全部にチェックが入っていて、そのまま押せば全部をコミットする。外したファイルは次の機会に残る。
export const dlg = $('#commit-dlg');
const unpicked = new Set(); // 利用者がチェックを外したパス
let committing = false;

const pendingFiles = () => S.data?.pending || [];
// 競合が残っているファイルは、解決したかどうかをこの画面では判断できないので選ばせない。
const pickable = (p) => p.status !== 'conflict';
const pickedFiles = () => pendingFiles().filter((p) => pickable(p) && !unpicked.has(p.path));

export function renderCommitButton() {
  const btn = $('#btn-commit');
  const n = pendingFiles().length;
  // 起動したままの古いサーバーは、未コミットの一覧を返さない。コミットも受け付けないので、ボタンを出さない。
  btn.hidden = !Array.isArray(S.data.pending);
  btn.disabled = n === 0;
  $('#commit-count').textContent = n ? ` ${n}` : '';
  btn.title = n
    ? `まだコミットしていない変更が ${n} ファイルあります。押すと、コミットするファイルを選ぶ画面が開きます。`
    : 'まだコミットしていない変更はありません';
  if (dlg.open) renderCommitFiles();
}

function renderCommitFiles() {
  const list = pendingFiles();
  const viewed = new Set(S.data.files.filter(isViewed).map((f) => f.path));
  $('#commit-files').innerHTML = list.length
    ? list
        .map((p) => {
          const ok = pickable(p);
          const tags = [];
          if (!ok) tags.push('競合を解決してから');
          if (p.untracked) tags.push('未追跡');
          if (viewed.has(p.path)) tags.push('確認済み');
          return (
            `<label${ok ? '' : ' class="off"'}>` +
            `<input type="checkbox" data-path="${esc(p.path)}"${ok && !unpicked.has(p.path) ? ' checked' : ''}${ok ? '' : ' disabled'}>` +
            `<span class="st st-${p.status}" title="${STATUS_LABEL[p.status] || '競合'}">${STATUS_LETTER[p.status] || 'U'}</span>` +
            `<span class="p">${p.from ? `<span class="old">${esc(p.from)}</span> → ` : ''}${esc(p.path)}</span>` +
            tags.map((t) => `<span class="tag">${t}</span>`).join('') +
            '</label>'
          );
        })
        .join('')
    : '<div class="none">まだコミットしていない変更はありません。</div>';
  syncCommitCount();
}

function syncCommitCount() {
  const n = pickedFiles().length;
  $('#commit-picked').textContent = `（${n} / ${pendingFiles().length} 件を選択）`;
  const go = $('#commit-go');
  go.disabled = committing || n === 0;
  go.textContent = committing ? 'コミットしています…' : n ? `${n} ファイルをコミットする` : 'コミットする';
  $('#commit-cancel').disabled = committing;
}

function showCommitError(message) {
  const el = $('#commit-error');
  el.hidden = !message;
  el.textContent = message;
}

$('#btn-commit').addEventListener('click', () => {
  unpicked.clear();
  showCommitError('');
  const d = S.data;
  const where = d.branch ? `ブランチ ${d.branch}` : 'ブランチなし（detached HEAD）';
  $('#commit-where').textContent = `${where} にコミットします。チェックを付けたファイルの、今の内容が入ります。push はしません。`;
  renderCommitFiles();
  dlg.showModal();
  $('#commit-msg').focus();
});
$('#commit-cancel').addEventListener('click', () => dlg.close());
// コミットの最中は、Esc で閉じさせない。結果を見られなくなるため。
dlg.addEventListener('cancel', (e) => {
  if (committing) e.preventDefault();
});
$('#commit-form').addEventListener('click', (e) => {
  const pick = e.target.dataset?.pick;
  if (!pick) return;
  unpicked.clear();
  if (pick !== 'all') {
    const viewed = new Set(S.data.files.filter(isViewed).map((f) => f.path));
    for (const p of pendingFiles()) if (pick === 'none' || !viewed.has(p.path)) unpicked.add(p.path);
  }
  renderCommitFiles();
});
$('#commit-files').addEventListener('change', (e) => {
  const path = e.target.dataset?.path;
  if (path == null) return;
  if (e.target.checked) unpicked.delete(path);
  else unpicked.add(path);
  syncCommitCount();
});
$('#commit-msg').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
    e.preventDefault();
    $('#commit-form').requestSubmit();
  }
});
$('#commit-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (committing) return;
  const message = $('#commit-msg').value.trim();
  const paths = pickedFiles().map((p) => p.path);
  if (!message) {
    showCommitError('コミットメッセージを書いてください。');
    $('#commit-msg').focus();
    return;
  }
  if (!paths.length) return;
  committing = true;
  showCommitError('');
  syncCommitCount();
  try {
    const res = await fetch('/api/commit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message, paths }),
    });
    const out = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(out.error || 'コミットできませんでした。サーバーが応えていないか、古いままの可能性があります。');
    committing = false;
    dlg.close();
    $('#commit-msg').value = '';
    toast(`${out.count} ファイルをコミットしました（${out.sha}）。push はまだしていません。`);
    afterCommit();
  } catch (err) {
    committing = false;
    // git やコミット時のフックが断った理由を、そのまま見せる。
    showCommitError(err.message || 'コミットできませんでした。');
    syncCommitCount();
  }
});
