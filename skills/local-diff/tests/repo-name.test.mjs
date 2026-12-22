// 画面に出すリポジトリの名前を確かめる。
// 実行: node --test tests/

import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { repoNameOf } from '../scripts/lib/git.mjs';
import { makeRepo } from './helpers.mjs';

describe('リポジトリの名前', () => {
  test('origin の URL の末尾を使う（.git は外す）', () => {
    const repo = makeRepo();
    try {
      repo.git('remote', 'set-url', 'origin', 'git@github.com:example/my-site.git');
      assert.equal(repoNameOf(repo.dir), 'my-site');
      repo.git('remote', 'set-url', 'origin', 'https://github.com/example/my-app/');
      assert.equal(repoNameOf(repo.dir), 'my-app');
    } finally {
      repo.cleanup();
    }
  });

  test('ワークツリーでも、ブランチ名のフォルダではなく元のリポジトリの名前を使う', () => {
    const repo = makeRepo();
    try {
      const wt = path.join(repo.top, 'feature-x');
      repo.git('worktree', 'add', '--quiet', '-b', 'feature-x', wt);
      repo.git('remote', 'set-url', 'origin', 'git@github.com:example/my-app.git');
      assert.equal(repoNameOf(wt), 'my-app');
      // origin がないときは、元のリポジトリのフォルダの名前（work）にする。
      repo.git('remote', 'remove', 'origin');
      assert.equal(repoNameOf(wt), 'work');
    } finally {
      repo.cleanup();
    }
  });
});
