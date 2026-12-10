// 比べる範囲（push 前／未コミット／ステージ済み／ブランチと比較）に応じて git から差分を取り、
// 画面に返す形にまとめる。

import { promises as fs } from 'node:fs';
import path from 'node:path';
import { readPending } from './commit.mjs';
import { parseDiff } from './parse-diff.mjs';
import { sha1 } from './util.mjs';

// git が空のツリーに割り当てる固定のハッシュ。コミットが 1 つもないリポジトリの比較元に使う。
const EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904';
// 未追跡ファイルを読み込む上限。これを超えるものは中身を出さない。
const UNTRACKED_MAX_BYTES = 1024 * 1024;
const UNTRACKED_MAX_FILES = 500;

// q: { mode, base, ctx, ws }
export async function buildDiff(repo, q) {
  const head = await repo.resolveCommit('HEAD');
  const branch = await repo.currentBranch();
  let target;
  let withUntracked = true;
  let base = null;
  let mergeBase = null;
  let commits = [];
  let mode = q.mode;
  let hasUpstream = false;

  if (mode === 'staged') {
    target = ['--cached'];
    withUntracked = false;
  } else if (mode === 'uncommitted' || !head) {
    mode = 'uncommitted';
    target = [head || EMPTY_TREE];
  } else {
    if (mode === 'unpushed') {
      // push したときにリモートへ届く変更を見せる。比べる相手は、今のブランチの push 先（上流ブランチ）の
      // 最後に push した状態。一度も push していないブランチには push 先がないので、ブランチ全体が
      // これから届く変更になる。そのときは既定の比較元から分岐した後のすべてを見せる。
      const up = await repo.upstreamOf();
      hasUpstream = up !== null;
      base = up ?? (await repo.detectDefaultBase());
    } else {
      mode = 'branch';
      base = q.base && (await repo.resolveCommit(q.base)) ? q.base : await repo.detectDefaultBase();
    }
    const baseSha = await repo.resolveCommit(base);
    // PR と同じく「分岐した時点」と比べる。比較元だけに入った変更は差分に出さない。
    try {
      mergeBase = (await repo.git(['merge-base', baseSha, head])).trim() || baseSha;
    } catch {
      mergeBase = baseSha; // 履歴がつながっていない場合は比較元そのものと比べる
    }
    target = [mergeBase];
    // 日時は「3 分前」のような相対表記にしない。時間がたつだけで応答が変わり、
    // 画面が「差分が変わった」と判断して描き直してしまうため。
    const log = await repo.git([
      'log',
      '-n',
      '300',
      '--date=format:%Y-%m-%d %H:%M',
      '--format=%h%x1f%s%x1f%an%x1f%ad',
      `${mergeBase}..${head}`,
    ]);
    commits = log
      .split('\n')
      .filter(Boolean)
      .map((l) => {
        const [sha, subject, author, when] = l.split('\x1f');
        return { sha, subject, author, when };
      });
  }

  const raw = await repo.git([
    'diff',
    '--no-color',
    '--no-ext-diff',
    '-M',
    '--src-prefix=a/',
    '--dst-prefix=b/',
    `--unified=${q.ctx}`,
    ...(q.ws ? ['-w'] : []),
    ...target,
    '--',
  ]);
  let files = parseDiff(raw);

  let untrackedOmitted = 0;
  if (withUntracked) {
    const u = await readUntracked(repo);
    untrackedOmitted = u.omitted;
    files = files.concat(u.files).sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
  }

  return {
    root: repo.root,
    repo: repo.name,
    branch,
    head: head ? head.slice(0, 7) : null,
    mode,
    base,
    hasUpstream,
    mergeBase: mergeBase ? mergeBase.slice(0, 7) : null,
    commits,
    untrackedOmitted,
    // どの範囲を見ていても、コミットできるのは「まだコミットしていない変更」なので、別に数えて返す。
    pending: await readPending(repo),
    totals: {
      files: files.length,
      additions: files.reduce((n, f) => n + f.additions, 0),
      deletions: files.reduce((n, f) => n + f.deletions, 0),
    },
    files,
  };
}

// git diff には出てこない未追跡ファイルを、全行が追加されたファイルとして並べる。
// .gitignore で無視されているものは含めない。
async function readUntracked(repo) {
  const out = await repo.git(['ls-files', '--others', '--exclude-standard', '-z']);
  const names = out.split('\0').filter(Boolean);
  const files = [];
  let omitted = 0;
  for (const name of names) {
    if (files.length >= UNTRACKED_MAX_FILES) {
      omitted++;
      continue;
    }
    const abs = path.join(repo.root, name);
    let st;
    try {
      st = await fs.lstat(abs);
    } catch {
      continue; // 一覧を取ってから読むまでの間に消えた
    }
    if (st.isDirectory()) continue; // 入れ子になった別のリポジトリ

    const f = {
      path: name,
      status: 'added',
      untracked: true,
      binary: false,
      additions: 0,
      deletions: 0,
      hunks: [],
    };
    if (st.isSymbolicLink()) {
      const linkTo = await fs.readlink(abs).catch(() => '');
      setAddedLines(f, [linkTo], true);
      f.rev = f.hash = sha1(`link\0${linkTo}`);
    } else if (st.size > UNTRACKED_MAX_BYTES) {
      f.note = `ファイルが大きいため中身を表示していません（${(st.size / 1024 / 1024).toFixed(1)} MB）`;
      f.rev = f.hash = sha1(`big\0${st.size}\0${st.mtimeMs}`);
    } else {
      const buf = await fs.readFile(abs).catch(() => null);
      if (!buf) continue;
      f.rev = f.hash = sha1(buf);
      if (buf.subarray(0, 8000).includes(0)) f.binary = true;
      else if (buf.length > 0) {
        const text = buf.toString('utf8');
        const noeol = !text.endsWith('\n');
        const ls = text.split('\n');
        if (!noeol) ls.pop();
        setAddedLines(f, ls, noeol);
      }
    }
    files.push(f);
  }
  return { files, omitted };
}

function setAddedLines(f, ls, noeol) {
  const lines = ls.map((s, i) => ({ t: '+', n: i + 1, s }));
  if (noeol && lines.length) lines[lines.length - 1].noeol = true;
  f.additions = lines.length;
  f.hunks = [{ header: `@@ -0,0 +1,${lines.length} @@`, lines }];
}
