// リポジトリを開いて、git を実行する。ブランチや比較元を調べる処理もここに置く。

import { execFile, execFileSync } from 'node:child_process';
import { realpathSync } from 'node:fs';
import path from 'node:path';

// 渡されたフォルダが入っているリポジトリの、いちばん上のフォルダ。git のリポジトリでなければ null。
export function findRoot(dir) {
  try {
    return execFileSync('git', ['-C', dir, 'rev-parse', '--show-toplevel'], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    }).trim();
  } catch {
    return null;
  }
}

// 画面に出すリポジトリの名前（my-app など）。
// フォルダの名前はワークツリーだとブランチ名になるので、まず origin の URL の末尾を使う。
// origin がなければ、本体の .git が入っているフォルダの名前（ワークツリーでも元のリポジトリの名前）を使う。
export function repoNameOf(root) {
  const run = (argv) => {
    try {
      return execFileSync('git', ['-C', root, ...argv], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
    } catch {
      return '';
    }
  };
  // 「git@github.com:org/my-app.git」「https://github.com/org/my-app」「/path/to/my-app.git」のどれからでも my-app を取る。
  const fromUrl = run(['remote', 'get-url', 'origin'])
    .replace(/\/+$/, '')
    .replace(/\.git$/, '')
    .split(/[/:]/)
    .pop();
  if (fromUrl) return fromUrl;
  const common = run(['rev-parse', '--path-format=absolute', '--git-common-dir']);
  if (common) {
    const b = path.basename(common);
    return b === '.git' ? path.basename(path.dirname(common)) : b.replace(/\.git$/, '');
  }
  return path.basename(root);
}

// root: リポジトリのいちばん上のフォルダ。
// preferredBase: 起動時に --base で指定された比較元。なければ origin の既定ブランチを探す。
export function openRepo(root, { preferredBase = null } = {}) {
  const name = repoNameOf(root);
  // シェルを通さずに git を実行する。利用者の git 設定で出力の形が変わらないよう、
  // パスの 8 進エスケープ（日本語のファイル名が読めなくなる）は切っておく。
  // literal: パスを書かれたとおりの文字列として扱う（「*」や「[」を含むファイル名を、パターンと解釈させない）。
  function git(argv, { literal = false } = {}) {
    return new Promise((resolve, reject) => {
      execFile(
        'git',
        ['-c', 'core.quotePath=false', ...(literal ? ['--literal-pathspecs'] : []), ...argv],
        {
          cwd: root,
          maxBuffer: 1024 * 1024 * 1024,
          encoding: 'utf8',
          // 画面は数秒おきに差分を取りに来る。そのたびに git がインデックスを書き換えようとすると、
          // 利用者が同時に実行した git のコマンドとぶつかる。読むだけの処理では書き換えさせない。
          env: { ...process.env, GIT_OPTIONAL_LOCKS: '0' },
        },
        (err, stdout, stderr) => {
          if (!err) return resolve(stdout);
          // コミット時のフックは、失敗の理由を標準出力に書くことがある。どちらも伝える。
          const said = [stderr, stdout].map((s) => (s || '').trim()).filter(Boolean).join('\n');
          reject(new Error(said || err.message));
        },
      );
    });
  }

  // 参照をコミットのハッシュに直す。存在しなければ null。
  // 「-」で始まる文字列は git のオプションとして解釈されるので受け付けない。
  async function resolveCommit(ref) {
    if (!ref || ref.startsWith('-')) return null;
    try {
      return (await git(['rev-parse', '--verify', '--quiet', `${ref}^{commit}`])).trim() || null;
    } catch {
      return null;
    }
  }

  async function detectDefaultBase() {
    if (preferredBase && (await resolveCommit(preferredBase))) return preferredBase;
    try {
      const r = (await git(['symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD'])).trim();
      if (r && (await resolveCommit(r))) return r;
    } catch {
      // origin/HEAD が設定されていないリポジトリ。下の候補を順に試す。
    }
    for (const c of ['origin/main', 'origin/master', 'origin/develop', 'main', 'master', 'develop']) {
      if (await resolveCommit(c)) return c;
    }
    return 'HEAD';
  }

  async function currentBranch() {
    try {
      return (await git(['symbolic-ref', '--quiet', '--short', 'HEAD'])).trim();
    } catch {
      return ''; // ブランチを指していない（detached HEAD）
    }
  }

  // 今のブランチの push 先（origin/feature/x のような上流ブランチ）。設定されていないか、
  // リモート側で消えていて参照できないときは null。
  async function upstreamOf() {
    try {
      const up = (await git(['rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{upstream}'])).trim();
      return up && (await resolveCommit(up)) ? up : null;
    } catch {
      return null;
    }
  }

  async function getRefs() {
    const out = await git(['for-each-ref', '--format=%(refname:short)', 'refs/heads', 'refs/remotes']);
    const branches = out.split('\n').filter((b) => b && !b.endsWith('/HEAD'));
    return {
      root,
      repo: name,
      defaultBase: await detectDefaultBase(),
      branches,
      pid: process.pid, // --stop が止める相手を知るために返す
    };
  }

  return {
    root,
    realRoot: realpathSync(root), // シンボリックリンクをたどった後の場所。リポジトリの外に出るパスの判定に使う
    name,
    git,
    resolveCommit,
    detectDefaultBase,
    currentBranch,
    upstreamOf,
    getRefs,
  };
}
