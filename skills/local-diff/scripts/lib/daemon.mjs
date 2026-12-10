// サーバーを裏で動かしたままにする仕組み（--ensure / --stop）。

import http from 'node:http';
import { execFile, spawn } from 'node:child_process';
import { sha1 } from './util.mjs';

// リポジトリごとに決まったポートを使う。置き場所から番号を決めるので、
// 起動し直しても URL が変わらず、ブラウザに保存した「確認済み」の印も引き継がれる。
// 番号がほかのリポジトリや別のプログラムと重なったときは、続く番号を順に試す。
const ENSURE_PORT_BASE = 47000;
const ENSURE_PORT_SPAN = 2000;
const ENSURE_TRIES = 20;
const firstPort = (root) => ENSURE_PORT_BASE + (parseInt(sha1(root).slice(0, 8), 16) % ENSURE_PORT_SPAN);

// ポートの状態を調べる。空いているか、このツールが動いているか（そのときはリポジトリと pid が分かる）、
// 別の何かが使っているか。
function probe(p) {
  return new Promise((resolve) => {
    const req = http.get({ host: '127.0.0.1', port: p, path: '/api/refs', timeout: 800 }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (c) => (body += c));
      res.on('end', () => {
        try {
          resolve({ free: false, info: JSON.parse(body) });
        } catch {
          resolve({ free: false, info: null });
        }
      });
    });
    req.on('timeout', () => req.destroy());
    req.on('error', (e) => resolve({ free: e.code === 'ECONNREFUSED', info: null }));
  });
}

async function findRunning(root) {
  const first = firstPort(root);
  let freePort = null;
  for (let p = first; p < first + ENSURE_TRIES; p++) {
    const r = await probe(p);
    if (r.info && r.info.root === root) return { port: p, pid: r.info.pid, freePort };
    if (r.free && freePort === null) freePort = p;
  }
  return { port: null, pid: null, freePort };
}

// このリポジトリ用のサーバーが動いていなければ裏で起動し、URL を出力する。動いていれば、その URL を出力する。
// script: 起動するサーバーのスクリプト。base: --base で指定された比較元。open: ブラウザも開くか。
export async function ensureRunning(root, { script, base = null, open = false }) {
  const found = await findRunning(root);
  let p = found.port;
  if (p === null) {
    if (found.freePort === null) {
      console.error('空いているポートが見つかりませんでした。');
      process.exit(1);
    }
    p = found.freePort;
    // 親（このコマンド）が終わっても動き続けるよう、切り離して起動する。
    // 誰も見なくなったサーバーが残り続けないよう、8 時間要求がなければ自分で終了させる。
    const child = spawn(
      process.execPath,
      [
        script,
        '--repo',
        root,
        '--port',
        String(p),
        '--strict-port',
        '--no-open',
        '--idle-exit',
        '480',
        ...(base ? ['--base', base] : []),
      ],
      { detached: true, stdio: 'ignore' },
    );
    child.unref();
    let up = false;
    for (let i = 0; i < 50 && !up; i++) {
      await new Promise((r) => setTimeout(r, 100));
      const r = await probe(p);
      up = Boolean(r.info && r.info.root === root);
    }
    if (!up) {
      console.error('サーバーを起動できませんでした。');
      process.exit(1);
    }
  }
  const url = `http://localhost:${p}`;
  console.log(url);
  if (open) openBrowser(url);
}

export async function stopRunning(root) {
  const found = await findRunning(root);
  if (found.port === null || !found.pid) {
    console.log('このリポジトリ用のサーバーは動いていません。');
    return;
  }
  process.kill(found.pid, 'SIGTERM');
  console.log(`止めました: http://localhost:${found.port}`);
}

export function openBrowser(url) {
  const cmd = process.platform === 'darwin' ? 'open' : process.platform === 'win32' ? 'cmd' : 'xdg-open';
  const args = process.platform === 'win32' ? ['/c', 'start', '', url] : [url];
  execFile(cmd, args, () => {});
}
