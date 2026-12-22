// サーバーを実際に起動し、画面と同じように HTTP で呼んで確かめる。
// 実行: node --test tests/

import { after, before, describe, test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { get, makeChanges, makeRepo, postCommit, request, startServer, withServer } from './helpers.mjs';

const filesByPath = (d) => Object.fromEntries(d.files.map((f) => [f.path, f]));
const paths = (list) => list.map((f) => f.path).sort();
// 行の種類と中身だけを「+TWO」のような形で並べる。
const lines = (f) => f.hunks.flatMap((h) => h.lines.map((l) => l.t + l.s));

describe('差分を読む', () => {
  let repo;
  let srv;
  before(async () => {
    repo = makeRepo();
    makeChanges(repo);
    fs.writeFileSync(path.join(repo.top, 'secret.md'), 'リポジトリの外にあるファイル\n');
    srv = await startServer(repo.dir);
  });
  after(() => {
    srv?.stop();
    repo?.cleanup();
  });

  test('リポジトリの情報を返す', async () => {
    const r = await get(srv, '/api/refs');
    assert.equal(r.status, 200);
    assert.equal(r.json.root, repo.dir);
    // フォルダの名前（work）ではなく、origin の URL の末尾（origin.git → origin）を名前にする。
    assert.equal(r.json.repo, 'origin');
    assert.equal(r.json.defaultBase, 'origin/main');
    assert.deepEqual(r.json.branches.sort(), ['main', 'origin/main']);
  });

  test('push 前: push していないコミットと、未コミットの変更をまとめて返す', async () => {
    const d = (await get(srv, '/api/diff?mode=unpushed')).json;
    assert.equal(d.mode, 'unpushed');
    assert.equal(d.branch, 'main');
    assert.equal(d.base, 'origin/main');
    assert.equal(d.hasUpstream, true);
    assert.deepEqual(d.commits.map((c) => c.subject), ['change a']);
    assert.deepEqual(paths(d.files), [
      'a.txt',
      'bin.dat',
      'docs/設計 メモ.md',
      'gone.txt',
      'new file.txt',
      'new-name.txt',
      'noeol.txt',
    ]);
    assert.equal(d.totals.files, 7);

    const f = filesByPath(d);
    assert.equal(f['a.txt'].status, 'modified');
    assert.deepEqual(lines(f['a.txt']), [' one', '-two', '+TWO', ' three']);
    assert.deepEqual([f['a.txt'].additions, f['a.txt'].deletions], [1, 1]);
    // 行番号は、変更前（o）と変更後（n）を別々に数える。
    assert.deepEqual(
      f['a.txt'].hunks[0].lines.map((l) => [l.o ?? null, l.n ?? null]),
      [[1, 1], [2, null], [null, 2], [3, 3]],
    );
  });

  test('push 前: ファイルの種類ごとの扱い', async () => {
    const f = filesByPath((await get(srv, '/api/diff?mode=unpushed')).json);
    // 空白と日本語を含むパスを、そのまま読める形で返す。
    assert.equal(f['docs/設計 メモ.md'].status, 'modified');
    assert.deepEqual(lines(f['docs/設計 メモ.md']), [' # 設計', ' ', '-本文', '+本文を直した']);
    // 名前だけの変更は、元の名前を添えて、中身の差分なしで返す。
    assert.equal(f['new-name.txt'].status, 'renamed');
    assert.equal(f['new-name.txt'].oldPath, 'old-name.txt');
    assert.deepEqual(f['new-name.txt'].hunks, []);
    assert.equal(f['gone.txt'].status, 'deleted');
    assert.deepEqual(lines(f['gone.txt']), ['-gone']);
    assert.equal(f['bin.dat'].binary, true);
    assert.deepEqual(f['bin.dat'].hunks, []);
    // 未追跡のファイルは、全行が追加されたものとして返す。
    assert.equal(f['new file.txt'].status, 'added');
    assert.equal(f['new file.txt'].untracked, true);
    assert.deepEqual(lines(f['new file.txt']), ['+hello']);
    // 末尾に改行のない行には印が付く。
    assert.deepEqual(
      f['noeol.txt'].hunks[0].lines.map((l) => [l.t + l.s, l.noeol === true]),
      [['-last', true], ['+changed', true]],
    );
  });

  test('未コミット: push していないコミットは含めない', async () => {
    const d = (await get(srv, '/api/diff?mode=uncommitted')).json;
    assert.equal(d.mode, 'uncommitted');
    assert.deepEqual(d.commits, []);
    assert.deepEqual(paths(d.files), ['bin.dat', 'docs/設計 メモ.md', 'gone.txt', 'new file.txt', 'new-name.txt', 'noeol.txt']);
  });

  test('ステージ済み: git add した変更だけを返す', async () => {
    const d = (await get(srv, '/api/diff?mode=staged')).json;
    assert.equal(d.mode, 'staged');
    assert.deepEqual(paths(d.files), ['new-name.txt']);
  });

  test('ブランチと比較: 指定したブランチから分岐した後の変更を返す', async () => {
    const d = (await get(srv, '/api/diff?mode=branch&base=origin/main')).json;
    assert.equal(d.mode, 'branch');
    assert.equal(d.base, 'origin/main');
    assert.equal(d.totals.files, 7);
    // 存在しない比較元を指定されたら、既定の比較元を使う。
    const fallback = (await get(srv, '/api/diff?mode=branch&base=no-such-branch')).json;
    assert.equal(fallback.base, 'origin/main');
  });

  test('知らない範囲を指定されたら、push 前として扱う', async () => {
    assert.equal((await get(srv, '/api/diff?mode=nonsense')).json.mode, 'unpushed');
    assert.equal((await get(srv, '/api/diff')).json.mode, 'unpushed');
  });

  test('前後の行数を指定できる', async () => {
    const f = filesByPath((await get(srv, '/api/diff?mode=unpushed&ctx=0')).json);
    assert.deepEqual(lines(f['a.txt']), ['-two', '+TWO']);
  });

  test('前後の行数を変えても、確認済みの判定に使う値は変わらない', async () => {
    const a = filesByPath((await get(srv, '/api/diff?mode=unpushed&ctx=0')).json)['a.txt'];
    const b = filesByPath((await get(srv, '/api/diff?mode=unpushed&ctx=3')).json)['a.txt'];
    assert.equal(a.hash, b.hash);
    assert.notEqual(a.rev, b.rev);
  });

  test('まだコミットしていないファイルの一覧を返す', async () => {
    const d = (await get(srv, '/api/diff?mode=unpushed')).json;
    const p = Object.fromEntries(d.pending.map((x) => [x.path, x]));
    assert.deepEqual(Object.keys(p).sort(), ['bin.dat', 'docs/設計 メモ.md', 'gone.txt', 'new file.txt', 'new-name.txt', 'noeol.txt']);
    assert.equal(p['gone.txt'].status, 'deleted');
    assert.equal(p['new-name.txt'].status, 'renamed');
    assert.equal(p['new-name.txt'].from, 'old-name.txt');
    assert.equal(p['new file.txt'].status, 'added');
    assert.equal(p['new file.txt'].untracked, true);
    assert.equal(p['docs/設計 メモ.md'].status, 'modified');
  });

  test('内容が前回と同じなら、本体を送らない', async () => {
    const first = await get(srv, '/api/diff?mode=unpushed');
    assert.ok(first.headers.etag);
    const second = await get(srv, '/api/diff?mode=unpushed', { 'If-None-Match': first.headers.etag });
    assert.equal(second.status, 304);
    assert.equal(second.text, '');
  });

  test('Markdown のプレビュー用に、ファイルの中身を返す', async () => {
    const q = (p, mode = '') => `/api/file?path=${encodeURIComponent(p)}${mode && `&mode=${mode}`}`;
    const now = await get(srv, q('docs/設計 メモ.md'));
    assert.equal(now.status, 200);
    assert.equal(now.text, '# 設計\n\n本文を直した\n');
    // 「ステージ済み」を見ているときは、ステージした内容（ここでは変更前と同じ）を返す。
    assert.equal((await get(srv, q('docs/設計 メモ.md', 'staged'))).text, '# 設計\n\n本文\n');
    assert.equal((await get(srv, q('a.txt'))).status, 400); // Markdown 以外は返さない
    assert.equal((await get(srv, q('../secret.md'))).status, 404); // リポジトリの外は読ませない
    assert.equal((await get(srv, q('.git/description.md'))).status, 404); // .git の中も読ませない
  });

  test('Markdown から参照される画像を返す', async () => {
    const svg = await get(srv, '/api/raw?path=docs/pic.svg');
    assert.equal(svg.status, 200);
    assert.equal(svg.headers['content-type'], 'image/svg+xml');
    assert.match(svg.headers['content-security-policy'], /sandbox/);
    assert.equal((await get(srv, '/api/raw?path=a.txt')).status, 404); // 画像以外は返さない
    assert.equal((await get(srv, '/api/raw?path=../x.png')).status, 404);
  });

  test('画面のファイルを返す', async () => {
    const page = await get(srv, '/');
    assert.equal(page.status, 200);
    assert.match(page.headers['content-type'], /text\/html/);
    assert.match((await get(srv, '/app.js')).headers['content-type'], /javascript/);
    assert.match((await get(srv, '/style.css')).headers['content-type'], /text\/css/);
    assert.equal((await get(srv, '/no-such-file')).status, 404);
    assert.equal((await get(srv, '/../server.mjs')).status, 404);
  });

  test('画面のスクリプトが読み込むファイルを、すべて返す', async () => {
    // app.js から順に import をたどり、どのファイルも取れることを確かめる。
    const seen = new Set();
    const queue = ['/app.js'];
    while (queue.length) {
      const target = queue.pop();
      if (seen.has(target)) continue;
      seen.add(target);
      const r = await get(srv, target);
      assert.equal(r.status, 200, `${target} を取れない`);
      assert.match(r.headers['content-type'], /javascript/);
      for (const m of r.text.matchAll(/^import .* from '(.+)';$/gm)) queue.push(new URL(m[1], `http://x${target}`).pathname);
    }
    assert.ok(seen.has('/js/state.js'));
    assert.ok(seen.size > 5);
    // js フォルダの外や、スクリプト以外のファイルは返さない。
    assert.equal((await get(srv, '/js/../../server.mjs')).status, 404);
    assert.equal((await get(srv, '/js/%2e%2e/index.html')).status, 404);
    assert.equal((await get(srv, '/index.html')).status, 404);
    assert.equal((await get(srv, '/js/no-such.js')).status, 404);
  });

  test('自分のマシンを指していない要求と、知らない操作は断る', async () => {
    assert.equal((await get(srv, '/api/refs', { Host: 'evil.example' })).status, 403);
    assert.equal((await request(srv, 'PUT', '/api/refs')).status, 405);
    assert.equal((await request(srv, 'POST', '/api/refs')).status, 405);
  });
});

describe('コミットする', () => {
  const head = (repo) => repo.git('rev-parse', 'HEAD').trim();
  const changed = (repo) => repo.git('show', '--name-status', '-M', '--format=', 'HEAD').trim().split('\n').sort();
  const status = (repo) => repo.git('status', '--porcelain').split('\n').filter(Boolean).sort();

  test('この画面から送られたのでない要求は断る', () =>
    withServer(makeChanges, async (repo, srv) => {
      const before = head(repo);
      const body = { message: 'x', paths: ['noeol.txt'] };
      assert.equal((await postCommit(srv, body, { Origin: null })).status, 403);
      assert.equal((await postCommit(srv, body, { Origin: 'https://example.com' })).status, 403);
      assert.equal((await postCommit(srv, body, { 'Content-Type': 'text/plain' })).status, 403);
      assert.equal((await postCommit(srv, body, { 'Sec-Fetch-Site': 'cross-site' })).status, 403);
      assert.equal(head(repo), before);
    }));

  test('メッセージが空なら断る', () =>
    withServer(makeChanges, async (repo, srv) => {
      const before = head(repo);
      const r = await postCommit(srv, { message: '  ', paths: ['noeol.txt'] });
      assert.equal(r.status, 400);
      assert.equal(head(repo), before);
    }));

  test('選んだファイルだけをコミットし、ほかはそのまま残す', () =>
    withServer(makeChanges, async (repo, srv) => {
      const r = await postCommit(srv, { message: 'pick two', paths: ['docs/設計 メモ.md', 'new file.txt'] });
      assert.equal(r.status, 200);
      assert.equal(r.json.count, 2);
      assert.ok(head(repo).startsWith(r.json.sha));
      assert.equal(repo.git('log', '-1', '--format=%s').trim(), 'pick two');
      assert.deepEqual(changed(repo), ['A\tnew file.txt', 'M\tdocs/設計 メモ.md']);
      // ステージ済みだった名前の変更は、選んでいないのでコミットに入らず、ステージされたまま残る。
      assert.deepEqual(status(repo), [' D gone.txt', ' M bin.dat', ' M noeol.txt', 'R  old-name.txt -> new-name.txt']);
    }));

  test('名前の変更と削除をコミットする', () =>
    withServer(makeChanges, async (repo, srv) => {
      const r = await postCommit(srv, { message: 'rename and delete', paths: ['new-name.txt', 'gone.txt'] });
      assert.equal(r.status, 200);
      assert.deepEqual(changed(repo), ['D\tgone.txt', 'R100\told-name.txt\tnew-name.txt']);
    }));

  test('全部を選ぶと、未コミットの変更が残らない', () =>
    withServer(makeChanges, async (repo, srv) => {
      const d = (await get(srv, '/api/diff?mode=unpushed')).json;
      const r = await postCommit(srv, { message: 'all', paths: d.pending.map((p) => p.path) });
      assert.equal(r.status, 200);
      assert.equal(r.json.count, 6);
      assert.deepEqual(status(repo), []);
      const after = (await get(srv, '/api/diff?mode=unpushed')).json;
      assert.deepEqual(after.pending, []);
      // コミットした変更は、push するまで「push 前」に残る。
      assert.equal(after.totals.files, 7);
      assert.equal(after.commits.length, 2);
    }));

  test('パターンに見える名前のファイルを選んでも、ほかのファイルを巻き込まない', () =>
    withServer(
      (repo) => {
        repo.write('[a].txt', 'bracket\n');
        repo.write('a.txt', 'one\ntwo\nthree\nfour\n');
      },
      async (repo, srv) => {
        const r = await postCommit(srv, { message: 'literal', paths: ['[a].txt'] });
        assert.equal(r.status, 200);
        assert.deepEqual(changed(repo), ['A\t[a].txt']);
        assert.deepEqual(status(repo), [' M a.txt']);
      },
    ));

  test('未コミットの一覧にないパスは、コミットしない', () =>
    withServer(makeChanges, async (repo, srv) => {
      const before = head(repo);
      const r = await postCommit(srv, { message: 'x', paths: ['../secret.md', 'a.txt', 'no-such-file.txt'] });
      assert.equal(r.status, 400);
      assert.equal(head(repo), before);
    }));

  test('フックが断ったら、その理由を返す', () =>
    withServer(
      (repo) => {
        makeChanges(repo);
        const hook = path.join(repo.dir, '.git/hooks/pre-commit');
        fs.writeFileSync(hook, '#!/bin/sh\necho "lint: 問題があります"\nexit 1\n');
        fs.chmodSync(hook, 0o755);
      },
      async (repo, srv) => {
        const before = head(repo);
        const r = await postCommit(srv, { message: 'x', paths: ['noeol.txt'] });
        assert.equal(r.status, 422);
        assert.match(r.json.error, /lint: 問題があります/);
        assert.equal(head(repo), before);
      },
    ));

  // 2 つのブランチで同じ行を変えて、マージを競合させる。
  const makeConflict = (repo) => {
    repo.git('checkout', '--quiet', '-b', 'side');
    repo.write('a.txt', 'one\nSIDE\nthree\n');
    repo.git('commit', '--quiet', '-am', 'side');
    repo.git('checkout', '--quiet', 'main');
    repo.write('a.txt', 'one\nMAIN\nthree\n');
    repo.git('commit', '--quiet', '-am', 'main');
    assert.throws(() => repo.git('merge', 'side'));
  };

  test('競合が残っているファイルは、コミットさせない', () =>
    withServer(makeConflict, async (repo, srv) => {
      const d = (await get(srv, '/api/diff?mode=uncommitted')).json;
      assert.deepEqual(d.pending.map((p) => [p.path, p.status]), [['a.txt', 'conflict']]);
      const before = head(repo);
      const r = await postCommit(srv, { message: 'x', paths: ['a.txt'] });
      assert.equal(r.status, 400);
      assert.match(r.json.error, /a\.txt/);
      assert.equal(head(repo), before);
    }));

  test('競合を解決してステージすれば、マージの途中でも全部をコミットできる', () =>
    withServer(
      (repo) => {
        makeConflict(repo);
        repo.write('a.txt', 'one\nBOTH\nthree\n');
        repo.git('add', 'a.txt');
      },
      async (repo, srv) => {
        const r = await postCommit(srv, { message: 'merge side', paths: ['a.txt'] });
        assert.equal(r.status, 200);
        // 親が 2 つあるコミット（マージコミット）になっている。
        assert.equal(repo.git('log', '-1', '--format=%P').trim().split(' ').length, 2);
        assert.deepEqual(status(repo), []);
      },
    ));
});
