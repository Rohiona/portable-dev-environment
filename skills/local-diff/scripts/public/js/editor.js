// ファイルをエディタで開く。

import { S } from './state.js';
import { toast } from './toast.js';

export const EDITOR_NAME = 'Zed';
const EDITOR_URL = 'zed://file';

// サーバーに頼んで、リポジトリのフォルダを Zed で開き、その中でファイルを表示する。
// ファイルだけでなくフォルダごと開くのは、呼び出し元や呼び出し先を Zed の中でたどれるようにするため。
export async function openInEditor(f, line) {
  try {
    const res = await fetch('/api/open', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: f.path, line: Number(line) || null }),
    });
    if (res.ok) return;
    // 501 は Zed のコマンドがないとき、405 は起動したままの古いサーバーのとき。どちらも下の方法に切り替える。
    if (res.status !== 501 && res.status !== 405) {
      const out = await res.json().catch(() => ({}));
      toast(out.error || `${EDITOR_NAME} で開けませんでした。`);
      return;
    }
  } catch {
    // サーバーに届かないときも、下の方法ならファイルは開ける。
  }
  toast(`フォルダごと開く方法が使えなかったので、ファイルだけを ${EDITOR_NAME} で開きます。`);
  // エディタ用の URL に移動しても、このページは閉じない。ブラウザがエディタを起動するだけ。
  window.location.href = editorUrl(f, line);
}

// Zed は「zed://file/絶対パス:行番号」の URL を開くと、そのファイルだけを開いてその行を表示する。
// サーバーに頼めないときの代わりに使う。
export function editorUrl(f, line) {
  // パスの区切りは残し、空白や「#」などの記号だけをエンコードする。
  const abs = `${S.refs.root}/${f.path}`.split('/').map(encodeURIComponent).join('/');
  return `${EDITOR_URL}${abs}${line ? `:${line}` : ''}`;
}

// 変更後のファイルで、最初に変更のある行。見出しのボタンはここを開く。
// 行が削除されただけの場所は、削除された行の直後に来る行を指す。
export function firstChangedLine(f) {
  for (const hk of f.hunks) {
    let next = Number((hk.header.match(/\+(\d+)/) || [0, 1])[1]);
    for (const l of hk.lines) {
      if (l.t === '+') return l.n;
      if (l.t === '-') return Math.max(1, next);
      next = l.n + 1;
    }
  }
  return null;
}
