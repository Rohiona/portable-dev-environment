// 画面からの要求を受ける HTTP の窓口。
// 読む窓口（差分、Markdown の中身、画像、画面のファイル）と、
// このマシンで何かを行う窓口（コミット、エディタで開く）がある。

import http from 'node:http';
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { commitFiles, UserError } from './commit.mjs';
import { buildDiff } from './diff.mjs';
import { EditorNotFound, openInEditor } from './editor.mjs';
import { sha1 } from './util.mjs';

// Markdown のプレビュー用に、リポジトリの中のファイルを返す窓口がある。
// 返すのは Markdown と、その中から参照される画像だけに限る。
const MARKDOWN_RE = /\.(md|mdx|markdown)$/i;
const PREVIEW_MAX_BYTES = 2 * 1024 * 1024;
const IMAGE_TYPES = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  gif: 'image/gif',
  webp: 'image/webp',
  avif: 'image/avif',
  svg: 'image/svg+xml',
};
const MODES = ['unpushed', 'branch', 'uncommitted', 'staged'];

const PUBLIC_DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'public');
const STATIC_TYPES = {
  html: 'text/html; charset=utf-8',
  js: 'text/javascript; charset=utf-8',
  css: 'text/css; charset=utf-8',
};

// 画面のファイルの置き場所と種類。public の直下と js フォルダにある、スクリプトとスタイルだけを返す。
// 名前に使える文字を英数字・「_」・「-」に限っているので、「..」で外のフォルダへ出ることはできない。
function staticFile(pathname) {
  if (pathname === '/') return ['index.html', STATIC_TYPES.html];
  const m = pathname.match(/^\/((?:js\/)?[\w-]+\.(js|css))$/);
  return m ? [m[1], STATIC_TYPES[m[2]]] : null;
}

// リポジトリからの相対パスを、実際のファイルの場所に直す。
// 「../」やシンボリックリンクでリポジトリの外に出るパスと、.git の中は null を返して読ませない。
async function resolveInRepo(repo, rel) {
  if (!rel || rel.includes('\0') || path.isAbsolute(rel)) return null;
  if (rel.split(/[\\/]/).includes('.git')) return null;
  let real;
  try {
    real = await fs.realpath(path.resolve(repo.realRoot, rel));
  } catch {
    return null;
  }
  return real.startsWith(repo.realRoot + path.sep) ? real : null;
}

function sendJson(req, res, status, obj) {
  const body = JSON.stringify(obj);
  const etag = `"${sha1(body)}"`;
  // 内容が前回と同じなら本体を送らない。画面側は 304 を受けたら何も描き直さない。
  if (status === 200 && req.headers['if-none-match'] === etag) {
    res.writeHead(304, { ETag: etag });
    res.end();
    return;
  }
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-cache',
    ETag: etag,
  });
  res.end(body);
}

function sendText(res, status, text) {
  res.writeHead(status);
  res.end(text);
}

// この画面が自分で送った要求かどうか。ブラウザは POST に送り元（Origin）を必ず付けるので、
// それがこのサーバー自身であることを確かめる。別のサイトからの要求は、送り元が違うのでここで落ちる。
function sentFromThisPage(req) {
  if (req.headers.origin !== `http://${req.headers.host}`) return false;
  const site = req.headers['sec-fetch-site'];
  if (site && site !== 'same-origin') return false;
  return (req.headers['content-type'] || '').startsWith('application/json');
}

function readBody(req, limit = 1024 * 1024) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (c) => {
      size += c.length;
      if (size > limit) {
        reject(new Error('要求が大きすぎます。'));
        req.destroy();
      } else chunks.push(c);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

// onRequest: 要求を受けるたびに呼ぶ。しばらく要求がなければ終了する、という判断に使う。
export function createServer(repo, { onRequest = () => {} } = {}) {
  // 画面は数秒おきに差分を取りに来る。同じ条件の計算が重なったら 1 回にまとめる。
  const inflight = new Map();
  function buildDiffOnce(q) {
    const key = JSON.stringify(q);
    if (!inflight.has(key)) {
      inflight.set(
        key,
        buildDiff(repo, q).finally(() => inflight.delete(key)),
      );
    }
    return inflight.get(key);
  }

  // ボタンを続けて押されても、コミットは 1 つずつ行う。
  let committing = null;
  async function commitOnce(message, paths) {
    if (committing) throw new UserError('前のコミットがまだ終わっていません。少し待ってから、もう一度押してください。');
    committing = commitFiles(repo, message, paths);
    try {
      return await committing;
    } finally {
      committing = null;
    }
  }

  async function handleCommit(req, res) {
    // リポジトリを書き換える要求は、この画面から送られたものだけを受ける。
    // ブラウザで開いている別のサイトが、このポートに向けてコミットさせるのを防ぐ。
    if (!sentFromThisPage(req)) return sendText(res, 403, 'forbidden');
    let body;
    try {
      body = JSON.parse(await readBody(req));
    } catch {
      body = null;
    }
    const message = typeof body?.message === 'string' ? body.message.trim() : '';
    const paths = Array.isArray(body?.paths) ? body.paths.filter((p) => typeof p === 'string') : [];
    if (!message) return sendJson(req, res, 400, { error: 'コミットメッセージを書いてください。' });
    try {
      sendJson(req, res, 200, await commitOnce(message, paths));
    } catch (e) {
      // git やコミット時のフックが断った理由は、そのまま画面に出す。
      sendJson(req, res, e instanceof UserError ? 400 : 422, { error: e.message });
    }
  }

  // リポジトリのフォルダをエディタで開き、その中で指定のファイルを表示する。
  async function handleOpen(req, res) {
    // このマシンでプログラムを起動する要求なので、コミットと同じく、この画面から送られたものだけを受ける。
    if (!sentFromThisPage(req)) return sendText(res, 403, 'forbidden');
    let body;
    try {
      body = JSON.parse(await readBody(req));
    } catch {
      body = null;
    }
    const rel = typeof body?.path === 'string' ? body.path : '';
    const line = Number.isInteger(body?.line) && body.line > 0 ? body.line : null;
    // 開くのは、リポジトリの中に今あるファイルだけ。削除されたファイルや、外のファイルは開かない。
    const real = await resolveInRepo(repo, rel);
    const stat = real ? await fs.stat(real).catch(() => null) : null;
    if (!stat?.isFile()) return sendJson(req, res, 404, { error: 'このファイルは手元にないので、開けません。' });
    try {
      await openInEditor(repo.root, path.resolve(repo.root, rel), line);
      sendJson(req, res, 200, { ok: true });
    } catch (e) {
      // コマンドが見つからないとき（501）は、画面の側がファイルだけを開く方法に切り替える。
      sendJson(req, res, e instanceof EditorNotFound ? 501 : 500, { error: e.message });
    }
  }

  async function handleDiff(req, res, url) {
    const ctxRaw = url.searchParams.get('ctx');
    const ctx = ctxRaw === 'all' ? 1000000 : Math.min(Math.max(parseInt(ctxRaw ?? '3', 10) || 0, 0), 1000000);
    const mode = url.searchParams.get('mode');
    sendJson(
      req,
      res,
      200,
      await buildDiffOnce({
        mode: MODES.includes(mode) ? mode : 'unpushed',
        base: url.searchParams.get('base') || '',
        ctx,
        ws: url.searchParams.get('ws') === '1',
      }),
    );
  }

  // Markdown のプレビューに使う、変更後のファイルの中身。
  // 「ステージ済み」を見ているときはステージした内容を、それ以外は今のファイルを返す。
  async function handleFile(req, res, url) {
    const rel = url.searchParams.get('path') || '';
    if (!MARKDOWN_RE.test(rel)) return sendJson(req, res, 400, { error: 'Markdown のファイルだけを表示できます。' });
    let text = null;
    if (url.searchParams.get('mode') === 'staged') {
      text = await repo.git(['show', `:${rel}`]).catch(() => null);
    } else {
      const real = await resolveInRepo(repo, rel);
      const stat = real ? await fs.stat(real).catch(() => null) : null;
      if (stat && stat.size > PREVIEW_MAX_BYTES) {
        return sendJson(req, res, 413, { error: 'ファイルが大きいため、プレビューを表示できません。' });
      }
      if (stat) text = await fs.readFile(real, 'utf8');
    }
    if (text === null) return sendJson(req, res, 404, { error: 'ファイルが見つかりません。' });
    res.writeHead(200, {
      'Content-Type': 'text/plain; charset=utf-8',
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
    });
    res.end(text);
  }

  // Markdown から相対パスで参照される画像。
  async function handleRaw(req, res, url) {
    const rel = url.searchParams.get('path') || '';
    const type = IMAGE_TYPES[rel.slice(rel.lastIndexOf('.') + 1).toLowerCase()];
    const real = type ? await resolveInRepo(repo, rel) : null;
    const body = real ? await fs.readFile(real).catch(() => null) : null;
    if (!body) return sendText(res, 404, 'not found');
    res.writeHead(200, {
      'Content-Type': type,
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
      // SVG は中にスクリプトを書ける。この URL を直接開かれても実行されないようにする。
      'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    });
    res.end(body);
  }

  // 画面のファイルは、要求のたびに読み直す。サーバーを起動したまま、画面だけを新しくできる。
  async function handleStatic(req, res, url) {
    const st = staticFile(url.pathname);
    const body = st ? await fs.readFile(path.join(PUBLIC_DIR, st[0])).catch(() => null) : null;
    if (!body) return sendText(res, 404, 'not found');
    res.writeHead(200, { 'Content-Type': st[1], 'Cache-Control': 'no-cache' });
    res.end(body);
  }

  return http.createServer(async (req, res) => {
    onRequest();
    try {
      // このサーバーはソースコードを返す。外部のサイトが別名でこのポートを指して
      // 中身を読み出すのを防ぐため、Host が自分のマシンを指す要求だけに応える。
      const host = (req.headers.host || '').replace(/:\d+$/, '');
      if (!['localhost', '127.0.0.1', '[::1]'].includes(host)) return sendText(res, 403, 'forbidden');
      const url = new URL(req.url, 'http://localhost');

      if (req.method === 'POST' && url.pathname === '/api/commit') return await handleCommit(req, res);
      if (req.method === 'POST' && url.pathname === '/api/open') return await handleOpen(req, res);
      if (req.method !== 'GET') return sendText(res, 405, 'method not allowed');
      if (url.pathname === '/api/refs') return sendJson(req, res, 200, await repo.getRefs());
      if (url.pathname === '/api/diff') return await handleDiff(req, res, url);
      if (url.pathname === '/api/file') return await handleFile(req, res, url);
      if (url.pathname === '/api/raw') return await handleRaw(req, res, url);
      return await handleStatic(req, res, url);
    } catch (e) {
      sendJson(req, res, 500, { error: e.message });
    }
  });
}
