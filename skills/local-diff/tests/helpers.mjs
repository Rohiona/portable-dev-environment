// テストで使う道具。一時的なリポジトリを作り、サーバーを起動して HTTP で呼ぶ。

import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SERVER = fileURLToPath(new URL('../scripts/server.mjs', import.meta.url));

// 実行する人の git 設定（署名、フックの置き場所、既定のブランチ名など）で結果が変わらないようにする。
export const GIT_ENV = {
  ...process.env,
  GIT_CONFIG_GLOBAL: os.devNull,
  GIT_CONFIG_NOSYSTEM: '1',
  GIT_AUTHOR_NAME: 'test',
  GIT_AUTHOR_EMAIL: 'test@example.com',
  GIT_COMMITTER_NAME: 'test',
  GIT_COMMITTER_EMAIL: 'test@example.com',
  // テストが、実行する人の画面で本物のエディタを起動しないようにする。
  // エディタを開くテストは、代わりのコマンドをここに指定してサーバーを起動する。
  LOCAL_DIFF_EDITOR: path.join(os.tmpdir(), 'local-diff-test-no-such-editor'),
};

// push 先（origin）のあるリポジトリを作る。最初のコミットは push 済みにしておく。
export function makeRepo() {
  const top = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'local-diff-test-')));
  const dir = path.join(top, 'work');
  const origin = path.join(top, 'origin.git');
  // 日本語のパスを、結果を比べやすいようにそのままの文字で出させる。
  const git = (...argv) =>
    execFileSync('git', ['-c', 'core.quotePath=false', ...argv], {
      cwd: dir,
      encoding: 'utf8',
      env: GIT_ENV,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
  const write = (rel, content) => {
    const abs = path.join(dir, rel);
    fs.mkdirSync(path.dirname(abs), { recursive: true });
    fs.writeFileSync(abs, content);
  };

  fs.mkdirSync(dir);
  execFileSync('git', ['init', '--quiet', '--bare', origin], { env: GIT_ENV });
  git('init', '--quiet', '-b', 'main');
  write('a.txt', 'one\ntwo\nthree\n');
  write('docs/設計 メモ.md', '# 設計\n\n本文\n');
  write('docs/pic.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>\n');
  write('old-name.txt', '名前を変えるファイル\n'.repeat(5));
  write('gone.txt', 'gone\n');
  write('bin.dat', Buffer.from([0, 1, 2, 3]));
  write('noeol.txt', 'last');
  git('add', '-A');
  git('commit', '--quiet', '-m', 'base');
  git('remote', 'add', 'origin', origin);
  git('push', '--quiet', '-u', 'origin', 'main');

  return {
    top,
    dir,
    git,
    write,
    remove: (rel) => fs.rmSync(path.join(dir, rel)),
    cleanup: () => fs.rmSync(top, { recursive: true, force: true }),
  };
}

// 差分の画面に出るひととおりの変更を作る。
// push していないコミットが 1 つ、ステージ済みの名前の変更、未ステージの変更・削除、未追跡のファイル。
export function makeChanges(repo) {
  repo.write('a.txt', 'one\nTWO\nthree\n');
  repo.git('commit', '--quiet', '-am', 'change a');
  repo.git('mv', 'old-name.txt', 'new-name.txt');
  repo.write('docs/設計 メモ.md', '# 設計\n\n本文を直した\n');
  repo.remove('gone.txt');
  repo.write('bin.dat', Buffer.from([0, 9, 9, 9]));
  repo.write('noeol.txt', 'changed');
  repo.write('new file.txt', 'hello\n');
}

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.on('error', reject);
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
  });
}

// env: サーバーに追加で渡す環境変数。
export async function startServer(dir, env = {}) {
  const port = await freePort();
  const child = spawn(
    process.execPath,
    [SERVER, '--repo', dir, '--port', String(port), '--strict-port', '--no-open'],
    { env: { ...GIT_ENV, ...env }, stdio: ['ignore', 'pipe', 'pipe'] },
  );
  await new Promise((resolve, reject) => {
    let out = '';
    const onData = (c) => {
      out += c;
      if (out.includes(`http://localhost:${port}`)) resolve();
    };
    child.stdout.on('data', onData);
    child.stderr.on('data', onData);
    child.on('exit', (code) => reject(new Error(`サーバーが起動せずに終わりました（${code}）\n${out}`)));
  });
  return { port, origin: `http://localhost:${port}`, stop: () => child.kill() };
}

// ブラウザの fetch と違い、Host や Origin を自由に付けられる形で呼ぶ。
// headers の値を null にすると、そのヘッダーを付けない。
export function request(srv, method, target, { headers = {}, body } = {}) {
  const all = { Host: `localhost:${srv.port}`, ...headers };
  for (const k of Object.keys(all)) if (all[k] == null) delete all[k];
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port: srv.port, method, path: target, headers: all }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        const text = Buffer.concat(chunks).toString('utf8');
        let json = null;
        try {
          json = JSON.parse(text);
        } catch {
          // JSON でない応答（ファイルの中身や、断ったときの短い文）
        }
        resolve({ status: res.statusCode, headers: res.headers, text, json });
      });
    });
    req.on('error', reject);
    req.end(body);
  });
}

export const get = (srv, target, headers) => request(srv, 'GET', target, { headers });

// 画面が送るのと同じ形で、サーバーに何かを頼む。
const post = (srv, target, body, headers) =>
  request(srv, 'POST', target, {
    headers: { Origin: srv.origin, 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify(body),
  });
export const postCommit = (srv, body, headers = {}) => post(srv, '/api/commit', body, headers);
export const postOpen = (srv, body, headers = {}) => post(srv, '/api/open', body, headers);

// リポジトリを作り、サーバーを起動して、終わったら片付ける。
export async function withServer(prepare, run) {
  const repo = makeRepo();
  let srv;
  try {
    prepare(repo);
    srv = await startServer(repo.dir);
    await run(repo, srv);
  } finally {
    srv?.stop();
    repo.cleanup();
  }
}
