// 「エディタで開く」の窓口を確かめる。本物の Zed は起動せず、渡された引数を記録するだけのコマンドを代わりに使う。
// 実行: node --test tests/

import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { makeChanges, makeRepo, postOpen, startServer } from './helpers.mjs';

// 代わりのコマンドを作る。呼ばれるたびに、受け取った引数を 1 行ずつ記録する。
function fakeEditor(repo, { fail = false } = {}) {
  const cmd = path.join(repo.top, 'fake-editor');
  const log = path.join(repo.top, 'fake-editor.log');
  fs.writeFileSync(
    cmd,
    `#!${process.execPath}\n` +
      `require('node:fs').appendFileSync(${JSON.stringify(log)}, JSON.stringify(process.argv.slice(2)) + '\\n');\n` +
      (fail ? `console.error('開けない理由');\nprocess.exit(3);\n` : ''),
    { mode: 0o755 },
  );
  const calls = () => (fs.existsSync(log) ? fs.readFileSync(log, 'utf8').trim().split('\n').map((l) => JSON.parse(l)) : []);
  return { cmd, calls };
}

// リポジトリと代わりのコマンドを用意し、サーバーを起動して、終わったら片付ける。
async function withEditor(run, { editor, fail } = {}) {
  const repo = makeRepo();
  let srv;
  try {
    makeChanges(repo);
    const fake = fakeEditor(repo, { fail });
    srv = await startServer(repo.dir, { LOCAL_DIFF_EDITOR: editor ?? fake.cmd });
    await run(repo, srv, fake.calls);
  } finally {
    srv?.stop();
    repo.cleanup();
  }
}

describe('エディタで開く', () => {
  test('リポジトリのフォルダを開いてから、その中のファイルを行番号つきで開く', async () => {
    await withEditor(async (repo, srv, calls) => {
      const r = await postOpen(srv, { path: 'docs/設計 メモ.md', line: 3 });
      assert.equal(r.status, 200);
      // 1 回目でフォルダ、2 回目でファイル。フォルダを先に開くので、ファイルはそのプロジェクトの中で開く。
      assert.deepEqual(calls(), [[repo.dir], [`${path.join(repo.dir, 'docs/設計 メモ.md')}:3`]]);
    });
  });

  test('行番号がなければ、ファイルの先頭を開く', async () => {
    await withEditor(async (repo, srv, calls) => {
      assert.equal((await postOpen(srv, { path: 'a.txt' })).status, 200);
      assert.equal((await postOpen(srv, { path: 'a.txt', line: '2; rm -rf /' })).status, 200);
      const file = path.join(repo.dir, 'a.txt');
      // 行番号が数でないときは、付けずに開く。
      assert.deepEqual(calls(), [[repo.dir], [file], [repo.dir], [file]]);
    });
  });

  test('画面以外から送られた要求は断り、何も起動しない', async () => {
    await withEditor(async (repo, srv, calls) => {
      const body = { path: 'a.txt', line: 1 };
      assert.equal((await postOpen(srv, body, { Origin: null })).status, 403);
      assert.equal((await postOpen(srv, body, { Origin: 'https://evil.example' })).status, 403);
      assert.equal((await postOpen(srv, body, { 'Sec-Fetch-Site': 'cross-site' })).status, 403);
      assert.equal((await postOpen(srv, body, { 'Content-Type': 'text/plain' })).status, 403);
      assert.deepEqual(calls(), []);
    });
  });

  test('手元にないファイルと、リポジトリの外のファイルは開かない', async () => {
    await withEditor(async (repo, srv, calls) => {
      fs.writeFileSync(path.join(repo.top, 'outside.txt'), 'リポジトリの外\n');
      for (const p of ['gone.txt', 'no-such.txt', '../outside.txt', path.join(repo.top, 'outside.txt'), '.git/config', 'docs', '']) {
        const r = await postOpen(srv, { path: p, line: 1 });
        assert.equal(r.status, 404, p);
      }
      assert.deepEqual(calls(), []);
    });
  });

  test('エディタのコマンドが見つからなければ、501 で知らせる', async () => {
    await withEditor(
      async (repo, srv) => {
        const r = await postOpen(srv, { path: 'a.txt', line: 1 });
        assert.equal(r.status, 501);
        assert.match(r.json.error, /見つかりません/);
      },
      { editor: path.join(import.meta.dirname, 'no-such-editor') },
    );
  });

  test('エディタのコマンドが失敗したら、その理由を返し、ファイルは開かない', async () => {
    await withEditor(
      async (repo, srv, calls) => {
        const r = await postOpen(srv, { path: 'a.txt', line: 1 });
        assert.equal(r.status, 500);
        assert.match(r.json.error, /開けない理由/);
        // フォルダを開くところで失敗したので、ファイルを開く 2 回目は呼ばない。
        assert.deepEqual(calls(), [[repo.dir]]);
      },
      { fail: true },
    );
  });
});
