'use strict';

const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const crypto = require('node:crypto');
const { spawn, execFile } = require('node:child_process');
const { promisify } = require('node:util');
const run = promisify(execFile);
const cache = path.join(__dirname, '.cache');
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function prepareCache() {
  fs.mkdirSync(cache, { recursive: true, mode: 0o700 });
  if (fs.lstatSync(cache).isSymbolicLink()) throw new Error('Invalid preview cache directory');
}

function readState(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); }
  catch { return null; }
}

async function isRunning(state) {
  if (!state || !Number.isInteger(state.port) || state.port < 1 || state.port > 65535 ||
      !Number.isInteger(state.pid) || !/^[a-f0-9]{32}$/.test(state.token || '')) return false;
  return new Promise((resolve) => {
    const request = http.get({
      host: '127.0.0.1', port: state.port,
      path: `/__zed_preview_health__/${state.token}`, timeout: 600,
    }, (response) => {
      let body = '';
      response.on('data', (chunk) => { body += chunk; if (body.length > 4096) request.destroy(); });
      response.on('end', () => {
        try {
          const result = JSON.parse(body);
          resolve(response.statusCode === 200 && result.token === state.token && result.pid === state.pid);
        } catch { resolve(false); }
      });
      response.on('error', () => resolve(false));
    });
    request.on('timeout', () => { request.destroy(); resolve(false); });
    request.on('error', () => resolve(false));
  });
}

function serve(root, stateFile, token) {
  const liveServer = require('live-server');
  const canonicalRoot = fs.realpathSync(root);
  const middleware = (request, response, next) => {
    if (request.url === `/__zed_preview_health__/${token}`) {
      response.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
      response.end(JSON.stringify({ token, pid: process.pid }));
      return;
    }
    let pathname;
    try { pathname = decodeURIComponent(new URL(request.url, 'http://127.0.0.1').pathname); }
    catch { response.writeHead(400).end(); return; }
    // Keep hidden files and symlinks outside the selected root out of the preview.
    if (pathname.split('/').some((part) => part.startsWith('.'))) {
      response.writeHead(403).end(); return;
    }
    const requested = path.resolve(canonicalRoot, `.${pathname}`);
    if (requested !== canonicalRoot && !requested.startsWith(canonicalRoot + path.sep)) {
      response.writeHead(403).end(); return;
    }
    try {
      const resolved = fs.realpathSync(requested);
      if (resolved !== canonicalRoot && !resolved.startsWith(canonicalRoot + path.sep)) {
        response.writeHead(403).end(); return;
      }
    } catch { /* The static server handles missing files. */ }
    response.setHeader('Cache-Control', 'no-store');
    next();
  };
  const server = liveServer.start({
    root: canonicalRoot, host: '127.0.0.1', port: 0, open: false,
    logLevel: 0, wait: 180,
    ignore: [/(^|[/\\])(node_modules|\.git)([/\\]|$)/],
    middleware: [middleware],
  });
  server.once('listening', () => {
    const state = { root: canonicalRoot, port: server.address().port, pid: process.pid, token };
    fs.writeFileSync(stateFile, JSON.stringify(state), { mode: 0o600 });
  });
  const cleanup = () => {
    if (readState(stateFile)?.pid === process.pid) {
      try { fs.unlinkSync(stateFile); } catch { /* Already removed. */ }
    }
    liveServer.shutdown();
    process.exit(0);
  };
  process.once('SIGTERM', cleanup);
  process.once('SIGINT', cleanup);
  server.on('error', () => { cleanup(); });
}

async function startOrReuse(root) {
  prepareCache();
  const id = crypto.createHash('sha256').update(root).digest('hex').slice(0, 24);
  const stateFile = path.join(cache, `${id}.json`);
  let state = readState(stateFile);
  if (state?.root === root && await isRunning(state)) return state;
  const token = crypto.randomBytes(16).toString('hex');
  const log = fs.openSync(path.join(cache, `${id}.log`), 'a', 0o600);
  const child = spawn(process.execPath, [__filename, '--serve', root, stateFile, token], {
    detached: true, cwd: root, stdio: ['ignore', log, log],
  });
  fs.closeSync(log);
  child.unref();
  let startError;
  child.once('error', (error) => { startError = error; });
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    if (startError) throw startError;
    state = readState(stateFile);
    if (state?.token === token && await isRunning(state)) return state;
    await pause(100);
  }
  // Only terminate the child created by this invocation.
  try { child.kill('SIGTERM'); } catch { /* Already exited. */ }
  throw new Error('プレビューを起動できませんでした。HTMLの保存先を確認してください。');
}

async function stopAll() {
  prepareCache();
  let count = 0;
  for (const filename of fs.readdirSync(cache).filter((name) => /^[a-f0-9]{24}\.json$/.test(name))) {
    const stateFile = path.join(cache, filename);
    const state = readState(stateFile);
    if (await isRunning(state)) {
      process.kill(state.pid, 'SIGTERM');
      count += 1;
    }
  }
  console.log(`HTMLプレビューを停止しました（${count}件）。`);
}

async function main() {
  const args = process.argv.slice(2);
  if (args[0] === '--serve') { serve(args[1], args[2], args[3]); return; }
  if (args[0] === '--stop-all') { await stopAll(); return; }
  const urlOnly = args[0] === '--url';
  if (urlOnly) args.shift();
  const filename = fs.realpathSync(args[0] || '');
  if (!fs.statSync(filename).isFile() || !/\.html?$/i.test(filename)) {
    throw new Error('保存済みのHTMLファイルを開いてから実行してください。');
  }
  let root = path.dirname(filename);
  if (args[1]) {
    const candidate = fs.realpathSync(args[1]);
    if (fs.statSync(candidate).isDirectory() && filename.startsWith(candidate + path.sep)) root = candidate;
  }
  const state = await startOrReuse(root);
  const relative = path.relative(root, filename).split(path.sep).map(encodeURIComponent).join('/');
  const url = `http://127.0.0.1:${state.port}/${relative}`;
  if (urlOnly) console.log(url);
  else {
    await run('/usr/bin/open', ['-a', 'Google Chrome', url]);
    console.log('ChromeでHTMLを開きました。保存すると自動更新されます。');
  }
}

main().catch((error) => { console.error(error.message); process.exitCode = 1; });
