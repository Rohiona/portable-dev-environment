import { globSync, realpathSync, statSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { extname, isAbsolute, join, matchesGlob, relative, resolve, sep } from 'node:path';
import ts from 'typescript';

export function contains(directory, file) {
  const name = relative(directory, file);
  return name !== '..' && !name.startsWith('..' + sep) && !isAbsolute(name);
}

export function projectFiles({ root, base, inputs, externalPaths, extensions, ignoredDirs, snapshot }) {
  const sourceRoot = resolve(root, base);
  const external = externalPaths.map(p => resolve(root, p));
  const files = new Set(inputs.map(({ path }) => resolve(sourceRoot, path)));
  const exists = new Map();
  // Git の比較では、ファイルの有無と設定の中身も同じ版から取る。
  // Git に含まれないインストール済みの外部パッケージだけは手元を使う。
  function fromGit(file) {
    return snapshot && !relative(root, file).split(sep).includes('node_modules');
  }
  function read(file) {
    if (!fromGit(file)) return ts.sys.readFile(file);
    const oid = snapshot[relative(root, file)];
    if (!oid) return undefined;
    return execFileSync('git', ['-C', root, 'cat-file', 'blob', oid], {encoding: 'utf8', maxBuffer: 16 * 1024 * 1024});
  }
  function isFile(file) {
    if (files.has(file)) return true;
    if (fromGit(file)) return Object.hasOwn(snapshot, relative(root, file));
    if (exists.has(file)) return exists.get(file);
    const present = contains(root, file) && statSync(file, { throwIfNoEntry: false })?.isFile() &&
      contains(root, realpathSync(file));
    exists.set(file, Boolean(present));
    return present;
  }

  function isExternal(file) {
    if (!contains(root, file)) return false;
    return relative(root, file).split(sep).some(part => ignoredDirs.includes(part)) ||
      external.some(dir => contains(dir, file));
  }

  function installed(directory) {
    if (!contains(root, directory) || !statSync(directory, { throwIfNoEntry: false })?.isDirectory()) return;
    const folder = realpathSync(directory);
    if (contains(root, folder)) return folder;
  }

  function manifests(directory, pattern) {
    if (snapshot) {
      return Object.keys(snapshot)
        .filter(path => path.endsWith('/package.json') && matchesGlob(path, join(relative(root, directory), pattern)))
        .map(path => join(root, path));
    }
    return globSync(pattern, {
      cwd: directory, exclude: name => name.split(sep).some(part => ignoredDirs.includes(part)),
    }).map(path => join(directory, path));
  }

  return {
    root, sourceRoot, files, isFile, isExternal, installed, manifests,
    isSource: file => extensions.includes(extname(file)),
    realFile: file => fromGit(file) ? file : realpathSync(file),
    read,
  };
}
