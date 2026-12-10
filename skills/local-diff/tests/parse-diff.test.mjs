// git diff の出力を読む処理を、文字列だけで確かめる。
// 実行: node --test tests/

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseDiff, unquotePath } from '../scripts/lib/parse-diff.mjs';

const diff = (...rows) => rows.join('\n') + '\n';
const lines = (f) => f.hunks.flatMap((h) => h.lines.map((l) => l.t + l.s));

test('差分がなければ、ファイルは 0 件', () => {
  assert.deepEqual(parseDiff(''), []);
});

test('変更されたファイルを、行の種類と行番号つきで返す', () => {
  const [f] = parseDiff(
    diff(
      'diff --git a/src/a.js b/src/a.js',
      'index 1111111..2222222 100644',
      '--- a/src/a.js',
      '+++ b/src/a.js',
      '@@ -10,3 +10,4 @@ function f() {',
      ' keep',
      '-old',
      '+new 1',
      '+new 2',
      ' end',
    ),
  );
  assert.equal(f.path, 'src/a.js');
  assert.equal(f.status, 'modified');
  assert.deepEqual([f.additions, f.deletions], [2, 1]);
  assert.equal(f.hunks[0].header, '@@ -10,3 +10,4 @@ function f() {');
  assert.deepEqual(f.hunks[0].lines, [
    { t: ' ', o: 10, n: 10, s: 'keep' },
    { t: '-', o: 11, s: 'old' },
    { t: '+', n: 11, s: 'new 1' },
    { t: '+', n: 12, s: 'new 2' },
    { t: ' ', o: 12, n: 13, s: 'end' },
  ]);
});

test('中身が「--- 」「+++ 」で始まる行を、ファイルの見出しと取り違えない', () => {
  const files = parseDiff(
    diff(
      'diff --git a/f.txt b/f.txt',
      '--- a/f.txt',
      '+++ b/f.txt',
      '@@ -1,3 +1,3 @@',
      ' keep',
      '--- a/looks-like-header', // 「-- a/looks-like-header」という行の削除
      '+++ b/looks-like-header', // 「++ b/looks-like-header」という行の追加
      ' end',
      'diff --git a/g.txt b/g.txt',
      '--- a/g.txt',
      '+++ b/g.txt',
      '@@ -1 +1 @@',
      '-x',
      '+y',
    ),
  );
  assert.deepEqual(files.map((f) => f.path), ['f.txt', 'g.txt']);
  assert.deepEqual(lines(files[0]), [' keep', '--- a/looks-like-header', '+++ b/looks-like-header', ' end']);
  // 行数を省いた見出し（@@ -1 +1 @@）は、1 行ずつとして読む。
  assert.deepEqual(lines(files[1]), ['-x', '+y']);
});

test('追加されたファイルと削除されたファイル', () => {
  const [added, deleted] = parseDiff(
    diff(
      'diff --git a/new.txt b/new.txt',
      'new file mode 100644',
      '--- /dev/null',
      '+++ b/new.txt',
      '@@ -0,0 +1 @@',
      '+hello',
      'diff --git a/old.txt b/old.txt',
      'deleted file mode 100644',
      '--- a/old.txt',
      '+++ /dev/null',
      '@@ -1 +0,0 @@',
      '-bye',
    ),
  );
  assert.deepEqual([added.path, added.status, lines(added)], ['new.txt', 'added', ['+hello']]);
  assert.deepEqual([deleted.path, deleted.status, lines(deleted)], ['old.txt', 'deleted', ['-bye']]);
});

test('名前だけの変更は、元の名前を添えて、中身なしで返す', () => {
  const [f] = parseDiff(
    diff('diff --git a/old name.txt b/new name.txt', 'similarity index 100%', 'rename from old name.txt', 'rename to new name.txt'),
  );
  assert.deepEqual([f.path, f.oldPath, f.status, f.hunks], ['new name.txt', 'old name.txt', 'renamed', []]);
});

test('名前を変えていないファイルには、元の名前を付けない', () => {
  const [f] = parseDiff(diff('diff --git a/a.txt b/a.txt', '--- a/a.txt', '+++ b/a.txt', '@@ -1 +1 @@', '-x', '+y'));
  assert.equal('oldPath' in f, false);
});

test('空白を含むパスは、git が末尾に付けるタブを外して読む', () => {
  const [f] = parseDiff(
    diff('diff --git a/my file.txt b/my file.txt', '--- a/my file.txt\t', '+++ b/my file.txt\t', '@@ -1 +1 @@', '-x', '+y'),
  );
  assert.equal(f.path, 'my file.txt');
});

test('git が引用符で囲んだパスを、元の文字に戻す', () => {
  const [f] = parseDiff(
    diff('diff --git "a/tab\\there.txt" "b/tab\\there.txt"', '--- "a/tab\\there.txt"', '+++ "b/tab\\there.txt"', '@@ -1 +1 @@', '-x', '+y'),
  );
  assert.equal(f.path, 'tab\there.txt');
  // 8 進で書かれた日本語（core.quotePath が有効なときの形）も戻せる。
  assert.equal(unquotePath('"docs/\\350\\250\\255\\350\\250\\210.md"'), 'docs/設計.md');
  assert.equal(unquotePath('"quote\\"and\\\\slash"'), 'quote"and\\slash');
  assert.equal(unquotePath('plain.txt'), 'plain.txt');
});

test('バイナリと、権限だけの変更', () => {
  const [bin, mode] = parseDiff(
    diff(
      'diff --git a/logo.png b/logo.png',
      'index 1111111..2222222 100644',
      'Binary files a/logo.png and b/logo.png differ',
      'diff --git a/run.sh b/run.sh',
      'old mode 100644',
      'new mode 100755',
    ),
  );
  assert.deepEqual([bin.path, bin.binary, bin.hunks], ['logo.png', true, []]);
  assert.deepEqual([mode.path, mode.oldMode, mode.newMode, mode.hunks], ['run.sh', '100644', '100755', []]);
});

test('末尾に改行のない行に印を付ける', () => {
  const [f] = parseDiff(
    diff(
      'diff --git a/a.txt b/a.txt',
      '--- a/a.txt',
      '+++ b/a.txt',
      '@@ -1 +1 @@',
      '-last',
      '\\ No newline at end of file',
      '+changed',
      '\\ No newline at end of file',
    ),
  );
  assert.deepEqual(f.hunks[0].lines, [
    { t: '-', o: 1, s: 'last', noeol: true },
    { t: '+', n: 1, s: 'changed', noeol: true },
  ]);
});

test('前後の行数が違っても、変更行が同じなら「確認済み」の判定に使う値は同じ', () => {
  const change = ['-old', '+new'];
  const [narrow] = parseDiff(diff('diff --git a/a.txt b/a.txt', '--- a/a.txt', '+++ b/a.txt', '@@ -2 +2 @@', ...change));
  const [wide] = parseDiff(
    diff('diff --git a/a.txt b/a.txt', '--- a/a.txt', '+++ b/a.txt', '@@ -1,3 +1,3 @@', ' before', ...change, ' after'),
  );
  const [other] = parseDiff(diff('diff --git a/a.txt b/a.txt', '--- a/a.txt', '+++ b/a.txt', '@@ -2 +2 @@', '-old', '+different'));
  assert.equal(narrow.hash, wide.hash);
  assert.notEqual(narrow.rev, wide.rev); // 表示を作り直すかどうかの判定に使う値は変わる
  assert.notEqual(narrow.hash, other.hash);
});
