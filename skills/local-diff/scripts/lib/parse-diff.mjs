// git diff の出力（unified diff の文字列）を、画面で使うファイルごと・ハンクごとの構造に直す。
// git を呼ばないので、文字列を渡すだけで試せる。

import crypto from 'node:crypto';
import { sha1 } from './util.mjs';

// git が引用符で囲んだパス（"..." の形。タブや引用符を含むとき）を元に戻す。
export function unquotePath(p) {
  if (!p.startsWith('"')) return p;
  const body = p.slice(1, p.endsWith('"') ? -1 : undefined);
  const bytes = [];
  for (let i = 0; i < body.length; i++) {
    const c = body[i];
    if (c !== '\\') {
      for (const b of Buffer.from(c, 'utf8')) bytes.push(b);
      continue;
    }
    const n = body[++i];
    const simple = { n: 10, t: 9, r: 13, '"': 34, '\\': 92, a: 7, b: 8, f: 12, v: 11 };
    if (n in simple) bytes.push(simple[n]);
    else if (/[0-7]/.test(n)) {
      bytes.push(parseInt(body.slice(i, i + 3), 8));
      i += 2;
    } else for (const b of Buffer.from(n, 'utf8')) bytes.push(b);
  }
  return Buffer.from(bytes).toString('utf8');
}

// 「--- a/path」「+++ b/path」から接頭辞を外す。空白を含むパスには git が末尾にタブを付ける。
function stripSide(s, prefix) {
  const p = unquotePath(s.replace(/\t$/, ''));
  if (p === '/dev/null') return null;
  return p.startsWith(prefix) ? p.slice(prefix.length) : p;
}

// unified diff のテキストを、ファイルごと・ハンクごとの構造に直す。
// ハンクの中身は @@ 行の行数で数えて読む。中身が「--- 」や「diff --git」で始まる行でも、
// ヘッダーと取り違えないようにするため。
export function parseDiff(text) {
  const lines = text.split('\n');
  const files = [];
  let f = null;
  let hunk = null;
  let oldLeft = 0;
  let newLeft = 0;
  let oldNo = 0;
  let newNo = 0;
  let start = 0;
  let digest = null;

  const finish = (end) => {
    if (!f) return;
    f.path = f.newPath ?? f.oldPath ?? f.fallbackPath ?? '(不明なパス)';
    if (f.status !== 'renamed' && f.status !== 'copied') delete f.oldPath;
    else if (f.oldPath === f.path) delete f.oldPath;
    delete f.newPath;
    delete f.fallbackPath;
    // rev は表示の作り直しを判断するための値（前後の行数が変わっても変わる）。
    // hash は「確認済み」の判定に使う値で、変更行だけから作る。前後の行数の設定を変えても、
    // 確認済みの印が外れないようにするため。
    f.rev = sha1(lines.slice(start, end).join('\n'));
    f.hash = digest.digest('hex');
    files.push(f);
    f = null;
    hunk = null;
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (hunk && (oldLeft > 0 || newLeft > 0)) {
      const c = line[0];
      const s = line.slice(1);
      if (c === '+') {
        hunk.lines.push({ t: '+', n: newNo++, s });
        newLeft--;
        f.additions++;
        digest.update(line + '\n');
      } else if (c === '-') {
        hunk.lines.push({ t: '-', o: oldNo++, s });
        oldLeft--;
        f.deletions++;
        digest.update(line + '\n');
      } else if (c === '\\') {
        const last = hunk.lines[hunk.lines.length - 1];
        if (last) last.noeol = true;
      } else {
        hunk.lines.push({ t: ' ', o: oldNo++, n: newNo++, s });
        oldLeft--;
        newLeft--;
      }
      continue;
    }

    if (line.startsWith('diff --git ')) {
      finish(i);
      start = i;
      digest = crypto.createHash('sha1');
      f = { status: 'modified', binary: false, additions: 0, deletions: 0, hunks: [] };
      // 「a/X b/X」は前半と後半が同じ長さになる。空白を含むパスでも切れ目を誤らない。
      const rest = line.slice('diff --git '.length);
      const quoted = rest.match(/^"a\/(.*)" "b\/(.*)"$/);
      if (quoted) f.fallbackPath = unquotePath(`"${quoted[2]}"`);
      else if ((rest.length - 5) % 2 === 0) f.fallbackPath = rest.slice(2, 2 + (rest.length - 5) / 2);
      continue;
    }
    if (!f) continue;

    if (line.startsWith('@@ ')) {
      const m = line.match(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/);
      if (!m) continue;
      oldNo = Number(m[1]);
      newNo = Number(m[3]);
      oldLeft = m[2] === undefined ? 1 : Number(m[2]);
      newLeft = m[4] === undefined ? 1 : Number(m[4]);
      hunk = { header: line, lines: [] };
      f.hunks.push(hunk);
      continue;
    }
    if (line.startsWith('\\')) {
      const last = hunk?.lines[hunk.lines.length - 1];
      if (last) last.noeol = true;
      continue;
    }

    if (line.startsWith('new file mode')) f.status = 'added';
    else if (line.startsWith('deleted file mode')) f.status = 'deleted';
    else if (line.startsWith('rename from ')) {
      f.status = 'renamed';
      f.oldPath = unquotePath(line.slice('rename from '.length));
    } else if (line.startsWith('rename to ')) f.newPath = unquotePath(line.slice('rename to '.length));
    else if (line.startsWith('copy from ')) {
      f.status = 'copied';
      f.oldPath = unquotePath(line.slice('copy from '.length));
    } else if (line.startsWith('copy to ')) f.newPath = unquotePath(line.slice('copy to '.length));
    else if (line.startsWith('old mode ')) f.oldMode = line.slice('old mode '.length);
    else if (line.startsWith('new mode ')) f.newMode = line.slice('new mode '.length);
    else if (line.startsWith('--- ')) {
      const p = stripSide(line.slice(4), 'a/');
      if (p !== null && f.oldPath === undefined) f.oldPath = p;
    } else if (line.startsWith('+++ ')) {
      const p = stripSide(line.slice(4), 'b/');
      if (p !== null && f.newPath === undefined) f.newPath = p;
    } else if (line.startsWith('Binary files ') || line.startsWith('GIT binary patch')) f.binary = true;

    // 中身のない変更（バイナリ、名前だけの変更、権限だけの変更）も、
    // 内容が変われば「確認済み」が外れるようにヘッダーを判定の材料に含める。
    if (!line.startsWith('@@') && !line.startsWith('--- ') && !line.startsWith('+++ ')) digest.update(line + '\n');
  }
  finish(lines.length);
  return files;
}
