#!/usr/bin/env node
// ローカル差分ビューア
// git の差分を JSON にして返し、ブラウザで PR の差分画面のように表示する。
// 依存パッケージなし。Node 18 以上と git があれば動く。
//
// このファイルは入口で、引数を読んで起動するだけ。中身は lib/ にある。
//   lib/git.mjs         リポジトリを開いて git を実行する
//   lib/diff.mjs        比べる範囲に応じて差分を取り、画面に返す形にまとめる
//   lib/parse-diff.mjs  git diff の出力を、ファイルごと・ハンクごとの構造に直す
//   lib/commit.mjs      未コミットの変更を調べ、選ばれたファイルをコミットする
//   lib/editor.mjs      リポジトリのフォルダをエディタで開き、その中でファイルを表示する
//   lib/http.mjs        画面からの要求を受ける窓口
//   lib/daemon.mjs      裏で動かしたままにする仕組み（--ensure / --stop）

import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { ensureRunning, openBrowser, stopRunning } from './lib/daemon.mjs';
import { findRoot, openRepo } from './lib/git.mjs';
import { createServer } from './lib/http.mjs';

const HELP = `ローカル差分ビューア

使い方:
  node server.mjs [リポジトリのパス] [オプション]

オプション:
  -C, --repo <path>   対象のリポジトリ（省略時は今いるディレクトリ）
  -b, --base <ref>    比較元のブランチ（省略時は origin の既定ブランチ）
  -p, --port <n>      待ち受けるポート（省略時は 4983。使用中なら次の番号を試す）
      --no-open       ブラウザを自動で開かない
  -h, --help          この説明を表示する

裏で動かしたままにする使い方:
      --ensure        このリポジトリ用のサーバーが動いていなければ裏で起動し、URL だけを出力して終わる。
                      動いていればその URL を出力する。ポートはリポジトリごとに決まった番号になる。
                      ブラウザは開かない（開くときは --open を付ける）。
      --stop          --ensure で起動した、このリポジトリ用のサーバーを止める
      --idle-exit <分> 指定した分数のあいだ画面からの要求がなければ、自分で終了する
`;

function parseArgs(argv) {
  const o = {
    repo: process.cwd(),
    port: 4983,
    base: null,
    open: true,
    help: false,
    ensure: false,
    stop: false,
    forceOpen: false,
    strictPort: false,
    idleExit: 0,
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '-h' || a === '--help') o.help = true;
    else if (a === '--no-open') o.open = false;
    else if (a === '--open') o.forceOpen = true;
    else if (a === '--ensure') o.ensure = true;
    else if (a === '--stop') o.stop = true;
    else if (a === '--strict-port') o.strictPort = true;
    else if (a === '--idle-exit') o.idleExit = Number(argv[++i]) || 0;
    else if (a === '-C' || a === '--repo') o.repo = argv[++i];
    else if (a === '-b' || a === '--base') o.base = argv[++i];
    else if (a === '-p' || a === '--port') o.port = Number(argv[++i]);
    else if (!a.startsWith('-')) o.repo = a;
    else {
      console.error(`不明なオプションです: ${a}\n`);
      process.stdout.write(HELP);
      process.exit(1);
    }
  }
  if (!o.repo || !Number.isInteger(o.port) || o.port < 1 || o.port > 65535) {
    process.stdout.write(HELP);
    process.exit(1);
  }
  return o;
}

const opts = parseArgs(process.argv.slice(2));
if (opts.help) {
  process.stdout.write(HELP);
  process.exit(0);
}

const root = findRoot(opts.repo);
if (!root) {
  console.error(`git のリポジトリではありません: ${path.resolve(opts.repo)}`);
  process.exit(1);
}

// ---------------------------------------------------------------- 裏で動かす（--ensure / --stop）

if (opts.ensure || opts.stop) {
  if (opts.stop) await stopRunning(root);
  else await ensureRunning(root, { script: fileURLToPath(import.meta.url), base: opts.base, open: opts.forceOpen });
  // ブラウザを開くコマンドを投げ終えてから終わる
  await new Promise((r) => setTimeout(r, opts.forceOpen ? 300 : 0));
  process.exit(0);
}

// ---------------------------------------------------------------- 起動

let lastRequestAt = Date.now();
const server = createServer(openRepo(root, { preferredBase: opts.base }), {
  onRequest: () => {
    lastRequestAt = Date.now();
  },
});

if (opts.idleExit > 0) {
  // 画面は見えているあいだ数秒おきに取りに来る。要求が途絶えたら、もう見られていないとみなす。
  setInterval(() => {
    if (Date.now() - lastRequestAt > opts.idleExit * 60 * 1000) process.exit(0);
  }, 60 * 1000).unref();
}

let port = opts.port;
let tries = 0;
server.on('error', (e) => {
  if (e.code === 'EADDRINUSE' && !opts.strictPort && tries++ < 20) {
    port++;
    server.listen(port, '127.0.0.1');
    return;
  }
  console.error(`サーバーを起動できませんでした: ${e.message}`);
  process.exit(1);
});
server.on('listening', () => {
  const url = `http://localhost:${port}`;
  console.log(`差分を表示しています: ${url}`);
  console.log(`リポジトリ: ${root}`);
  console.log('止めるときは Ctrl+C を押してください。');
  if (opts.open) openBrowser(url);
});
// 自分のマシンからの接続だけを受ける。同じネットワークの他の端末からは見えない。
server.listen(port, '127.0.0.1');
