// git status の出力から「まだコミットしていないファイルの一覧」を作る処理を、文字列だけで確かめる。
// 実行: node --test tests/

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseStatus } from '../scripts/lib/commit.mjs';

// git status --porcelain=v1 -z は、項目を NUL 文字で区切って出す。
const status = (...entries) => entries.join('\0') + '\0';

test('変更がなければ、0 件', () => {
  assert.deepEqual(parseStatus(''), []);
});

test('変更・追加・削除・未追跡を見分ける', () => {
  assert.deepEqual(parseStatus(status(' M a.txt', 'M  b.txt', 'MM c.txt', 'A  new.txt', ' D gone.txt', 'D  staged-gone.txt', '?? note.md')), [
    { path: 'a.txt', status: 'modified' },
    { path: 'b.txt', status: 'modified' },
    { path: 'c.txt', status: 'modified' },
    { path: 'new.txt', status: 'added' },
    { path: 'gone.txt', status: 'deleted' },
    { path: 'staged-gone.txt', status: 'deleted' },
    { path: 'note.md', status: 'added', untracked: true },
  ]);
});

test('名前の変更とコピーは、次の区切りにある元のパスを添える', () => {
  assert.deepEqual(parseStatus(status('R  new.txt', 'old.txt', 'C  copy.txt', 'orig.txt', ' M after.txt')), [
    { path: 'new.txt', status: 'renamed', from: 'old.txt' },
    { path: 'copy.txt', status: 'copied', from: 'orig.txt' },
    // 元のパスを 1 件のファイルとして数えず、その次の項目を正しく読む。
    { path: 'after.txt', status: 'modified' },
  ]);
});

test('空白や日本語を含むパスを、そのまま読む', () => {
  assert.deepEqual(parseStatus(status(' M docs/設計 メモ.md')), [{ path: 'docs/設計 メモ.md', status: 'modified' }]);
});

test('競合が残っているファイルを見分ける', () => {
  const codes = ['UU', 'AA', 'DD', 'AU', 'UA', 'DU', 'UD'];
  const list = parseStatus(status(...codes.map((c, i) => `${c} f${i}.txt`)));
  assert.deepEqual(list.map((p) => p.status), codes.map(() => 'conflict'));
});

test('入れ子になった別のリポジトリ（末尾が「/」の項目）は並べない', () => {
  assert.deepEqual(parseStatus(status('?? vendor/lib/', '?? real.txt')), [{ path: 'real.txt', status: 'added', untracked: true }]);
});
