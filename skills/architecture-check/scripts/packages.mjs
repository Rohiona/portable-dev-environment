// npm の実体がリポジトリ内なら、パッケージ名で書いた参照も層の検査に渡す。
import { dirname, extname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import ts from 'typescript';
import { parse as parseYaml } from 'yaml';
import { contains } from './project.mjs';

export function isVendorManifest(root, info) {
  return Boolean(info && contains(root, info.packageDirectory) &&
    relative(root, info.packageDirectory).split(sep).includes('node_modules'));
}

function readManifest(file, fs, parse = JSON.parse) {
  try {
    return parse(fs.read(file));
  } catch (error) {
    throw new Error(relative(fs.root, file) + ': ' + error.message);
  }
}

function workspacePackages(directory, manifest, fs) {
  const packages = new Map();
  const yaml = join(directory, 'pnpm-workspace.yaml');
  const workspaces = manifest.workspaces;
  const patterns = Array.isArray(workspaces) ? workspaces : workspaces?.packages;
  if (workspaces !== undefined && !Array.isArray(patterns)) {
    throw new Error(join(directory, 'package.json') + ': workspaces は配列か packages を含むオブジェクトで指定してください。');
  }
  const pnpm = fs.isFile(yaml) ? readManifest(yaml, fs, parseYaml)?.packages : [];
  if (!Array.isArray(pnpm)) throw new Error(yaml + ': packages にフォルダのパターンを指定してください。');
  const selected = new Set();
  for (const pattern of [...(patterns ?? []), ...pnpm]) {
    if (typeof pattern !== 'string') throw new Error(directory + '/package.json: workspaces の書式が不正です。');
    const exclude = pattern.startsWith('!');
    const dir = exclude ? pattern.slice(1) : pattern;
    if (!dir || isAbsolute(dir) || dir.split('/').includes('..')) {
      throw new Error(directory + '/package.json: workspaces にルート外のパスは指定できません: ' + pattern);
    }
    for (const file of fs.manifests(directory, join(dir, 'package.json'))) {
      if (exclude) selected.delete(file);
      else selected.add(file);
    }
  }
  for (const file of selected) {
    if (dirname(file) === directory || !fs.isFile(file)) continue;
    const { name } = readManifest(file, fs);
    if (!name) continue;
    if (packages.has(name)) throw new Error(file + ': workspaces のパッケージ名が重複しています: ' + name);
    packages.set(name, dirname(file));
  }
  return packages;
}

function packageLookup(fs) {
  const scopes = new Map();
  const cached = new Map();
  function scope(directory) {
    if (scopes.has(directory)) return scopes.get(directory);
    const file = join(directory, 'package.json');
    const info = fs.isFile(file) ? readManifest(file, fs) : {};
    const packages = workspacePackages(directory, info, fs);
    const deps = { ...info.devDependencies, ...info.dependencies, ...info.optionalDependencies };
    for (const [name, value] of Object.entries(deps)) {
      if (typeof value === 'string' && /^(file|link):/.test(value) && !value.endsWith('.tgz')) {
        packages.set(name, resolve(directory, value.slice(value.indexOf(':') + 1)));
      }
    }
    scopes.set(directory, packages);
    return packages;
  }

  // ルートの設定不備は import が一つもないときにも通知する。
  scope(fs.root);
  function lookup(directory, name) {
    const key = join(directory, 'node_modules', name);
    if (cached.has(key)) return cached.get(key);
    const local = scope(directory).get(name);
    const installed = fs.installed(key);
    let result;
    if (local) result = { folder: local, mount: key, internal: true };
    else if (installed) result = { folder: installed, mount: key, internal: !fs.isExternal(installed) };
    else if (directory !== fs.root) result = lookup(dirname(directory), name);
    cached.set(key, result);
    return result;
  }
  return lookup;
}

export function packageResolver(fs) {
  const lookup = packageLookup(fs);
  const options = { moduleResolution: ts.ModuleResolutionKind.Bundler, allowJs: true };
  const cache = ts.createModuleResolutionCache(fs.root, file => file, options);
  const mounts = new Map();
  function onDisk(file) {
    const index = file.lastIndexOf('/node_modules/');
    if (index < 0) return file;
    const modules = file.slice(0, index + '/node_modules/'.length);
    const { packageName, rest } = ts.parsePackageName(file.slice(modules.length));
    const folder = mounts.get(modules + packageName);
    return folder ? join(folder, rest) : file;
  }

  const host = {
    getCurrentDirectory: () => fs.root,
    fileExists: file => fs.isFile(onDisk(file)),
    readFile(file) {
      const path = onDisk(file);
      return path.endsWith('/package.json') && fs.isFile(path) ? fs.read(path) : undefined;
    },
  };

  return (spec, importer, overlapsAlias) => {
    const { packageName, rest } = ts.parsePackageName(spec);
    const internal = spec.startsWith('#');
    const pkg = internal ? undefined : lookup(dirname(importer), packageName);
    if (!pkg?.internal && !internal && !overlapsAlias) return;
    if (pkg?.internal && fs.isExternal(pkg.folder)) return { external: true };
    if (pkg?.internal) mounts.set(pkg.mount, pkg.folder);
    const result = ts.resolveModuleName(spec, importer, options, host, cache);
    if (result.resolvedModule) return { file: fs.realFile(onDisk(result.resolvedModule.resolvedFileName)) };
    if (pkg && rest && extname(rest) && !rest.split('/').includes('..')) {
      const asset = join(pkg.folder, rest);
      if (!fs.isSource(asset) && fs.isFile(asset)) return { external: true };
    }
    if (pkg?.internal) {
      // TS が実際に試した入口だけを使う。非公開のサブパスを dist の指定で許可しない。
      const candidates = (result.failedLookupLocations ?? [])
        .filter(file => file.startsWith(pkg.mount + sep))
        .map(onDisk).filter(file => fs.isSource(file));
      if (candidates.some(fs.isExternal)) return { external: true };
      const manifest = relative(fs.root, join(pkg.folder, 'package.json'));
      const candidate = candidates.length ? relative(fs.root, candidates[0]) : '公開されている入口なし';
      return { workspace: true, reason: manifest + '、探索先 ' + candidate };
    }
    if (overlapsAlias && !internal && packageName === spec) {
      const info = ts.resolvePackageNameToPackageJson(packageName, dirname(importer), options, host, cache);
      if (isVendorManifest(fs.root, info)) {
        return { external: true };
      }
    }
    return undefined;
  };
}
