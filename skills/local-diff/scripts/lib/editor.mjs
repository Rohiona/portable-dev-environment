// 差分の画面から、ファイルをエディタ（Zed）で開く。
// ファイルだけを開くのではなく、リポジトリのフォルダをプロジェクトとして開いたうえで、そのファイルを表示する。
// 呼び出し元や呼び出し先を、エディタの検索や定義へのジャンプでたどれるようにするため。

import { spawn } from 'node:child_process';
import os from 'node:os';
import path from 'node:path';

// Zed のコマンドが、このマシンに見つからなかったときのエラー。
export class EditorNotFound extends Error {}

// Zed のコマンドの候補。上から順に試す。
// 「zed」は Zed のメニューから入れるコマンドで、入れていない人もいるので、アプリに付属するものも探す。
// 環境変数 LOCAL_DIFF_EDITOR を設定すると、それだけを使う（別の場所に入れた場合と、テスト用）。
function candidates() {
  if (process.env.LOCAL_DIFF_EDITOR) return [process.env.LOCAL_DIFF_EDITOR];
  return [
    'zed',
    '/Applications/Zed.app/Contents/MacOS/cli',
    path.join(os.homedir(), 'Applications/Zed.app/Contents/MacOS/cli'),
    'zeditor',
  ];
}

// Zed が利用者に確認を出して待つことがある（フォルダの開き方を初めて聞くとき）。その返事を待てる長さにする。
const WAIT_MS = 60 * 1000;

// コマンドを実行する。コマンドがなければ false を返し、失敗で終われば理由を付けて投げる。
function run(cmd, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { stdio: ['ignore', 'ignore', 'pipe'] });
    let err = '';
    child.stderr.on('data', (c) => {
      if (err.length < 4000) err += c;
    });
    // 長く終わらないときは、開けたものとして先へ進む。サーバーの終了も妨げない。
    const timer = setTimeout(() => {
      child.stderr.destroy();
      child.unref();
      resolve(true);
    }, WAIT_MS);
    child.on('error', (e) => {
      clearTimeout(timer);
      if (e.code === 'ENOENT') resolve(false);
      else reject(e);
    });
    child.on('exit', (code) => {
      clearTimeout(timer);
      if (code === 0) resolve(true);
      else reject(new Error(err.trim() || `エディタのコマンドが失敗しました（終了コード ${code}）。`));
    });
  });
}

let found = null; // 一度見つけたコマンドは、次からそのまま使う
async function zed(args) {
  for (const cmd of found ? [found] : candidates()) {
    if (await run(cmd, args)) {
      found = cmd;
      return;
    }
  }
  throw new EditorNotFound('Zed のコマンドが見つかりません。');
}

// フォルダとファイルを 1 回で渡さず、2 回に分けて頼む。
// 1 回目でフォルダをプロジェクトとして開く。すでに開いていれば、Zed はそのウィンドウを前に出すだけで増やさない。
// 2 回目でファイルを渡すと、Zed はそのファイルを含むプロジェクトの中で開く。
// 1 回で渡すと「フォルダとファイルの組」という別のプロジェクトとして扱われ、押すたびに増えるおそれがある。
async function openProjectThenFile(root, file, line) {
  await zed([root]);
  await zed([line ? `${file}:${line}` : file]);
}

// 続けて押されても、押した順に 1 つずつ開く。
let last = Promise.resolve();
export function openInEditor(root, file, line) {
  const job = last.then(() => openProjectThenFile(root, file, line));
  last = job.catch(() => {});
  return job;
}
