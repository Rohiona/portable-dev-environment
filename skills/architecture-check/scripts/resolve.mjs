// 解析対象は呼び出し側が列挙したファイル。tsconfig の継承と相対パスの起点は
// TypeScript に任せ、別名に一致した参照が外部パッケージへ暗黙に流れるのを防ぐ。
import { contains, projectFiles } from './project.mjs';
import { isBuiltin } from 'node:module';
import { basename, dirname, extname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import ts from 'typescript';
import { packageResolver } from './packages.mjs';

function diagnosticText(diagnostic) {
  return ts.flattenDiagnosticMessageText(diagnostic.messageText, ' ');
}

function readConfig(filename, host, extended) {
  const parsed = ts.getParsedCommandLineOfConfigFile(filename, {}, host, extended);
  // CLI で選択したファイルが、この設定の対象に一つもないことはある。
  const errors = parsed.errors.filter(d => d.code !== 18003 && d.code !== 18002);
  if (errors.length) throw new Error(errors.map(diagnosticText).join('\n'));
  const { paths, baseUrl } = parsed.options;
  const config = {
    filename, baseUrl,
    files: new Set(parsed.fileNames),
    references: (parsed.projectReferences ?? []).map(ts.resolveProjectReferencePath),
  };
  if (!paths) return config;
  for (const [key, values] of Object.entries(paths)) {
    if (!key || key.split('*').length > 2 || !Array.isArray(values) || !values.length ||
        values.some(v => typeof v !== 'string' || !v || v.split('*').length > 2)) {
      throw new Error('compilerOptions.paths の指定が不正です: ' + key);
    }
  }
  return {
    ...config, paths,
    base: ts.getPathsBasePath(parsed.options, host),
    patterns: ts.tryParsePatterns(paths),
  };
}

// include / exclude は、参照されたどの設定がこのファイルを担当するかの選択にだけ使う。
// TypeScript に渡すディレクトリ一覧は検査対象のパスから組み立てる。
function directoryReader(root, files) {
  const tree = new Map();
  function addDirectory(path) {
    if (tree.has(path)) return tree.get(path);
    const entry = { files: [], directories: [] };
    tree.set(path, entry);
    if (path !== root) addDirectory(dirname(path)).directories.push(basename(path));
    return entry;
  }
  for (const file of files) addDirectory(dirname(file)).files.push(basename(file));
  const lookup = path => tree.get(path) ?? { files: [], directories: [] };
  return (path, extensions, excludes, includes, depth) =>
    ts.matchFiles(path, extensions, excludes, includes, true, root, depth, lookup, file => file);
}

function configLookup({ root, isFile, files, read }, explicit) {
  const byDirectory = new Map();
  const configs = new Map();
  const extended = new Map();
  const host = {
    getCurrentDirectory: () => root,
    useCaseSensitiveFileNames: true,
    readDirectory: directoryReader(root, files),
    fileExists: isFile,
    readFile: file => file.endsWith('.json') && isFile(file) ? read(file) : undefined,
    onUnRecoverableConfigFileDiagnostic: d => { throw new Error(diagnosticText(d)); },
  };
  function load(filename) {
    if (configs.has(filename)) return configs.get(filename);
    try {
      const config = readConfig(filename, host, extended);
      configs.set(filename, config);
      return config;
    } catch (error) {
      throw new Error(relative(root, filename) + ': ' + error.message);
    }
  }
  function nearest(directory) {
    if (byDirectory.has(directory)) return byDirectory.get(directory);
    const filename = ['tsconfig.json', 'jsconfig.json'].map(name => join(directory, name)).find(isFile);
    const config = filename ? load(filename) : directory === root ? undefined : nearest(dirname(directory));
    byDirectory.set(directory, config);
    return config;
  }
  if (explicit) {
    const selected = load(resolve(root, explicit));
    return () => selected;
  }
  const owners = new Map();
  function referencedFiles(solution) {
    if (owners.has(solution)) return owners.get(solution);
    const matches = new Map();
    const visited = new Set([solution.filename]);
    const pending = [...solution.references];
    while (pending.length) {
      const filename = pending.pop();
      if (visited.has(filename)) continue;
      visited.add(filename);
      const project = load(filename);
      pending.push(...project.references);
      for (const file of project.files) {
        if (files.has(file)) matches.set(file, matches.has(file) ? null : project);
      }
    }
    owners.set(solution, matches);
    return matches;
  }
  return file => {
    const config = nearest(dirname(file));
    if (!config?.references.length) return config;
    if (config.files.has(file) && (config.paths || config.baseUrl)) return config;
    const owner = referencedFiles(config).get(file);
    if (owner === null) {
      throw new Error(relative(root, file) + ' が複数の参照先に含まれます。個人設定の tsconfig を指定してください。');
    }
    return owner ?? config;
  };
}

// 完全一致を優先し、ワイルドカード同士はプレフィックスが最も長いものを使う。
// 同じ別名に複数の置換先があるときは指定された順番を保つ。
function aliasCandidates(config, spec) {
  if (!config?.patterns) return [];
  const match = ts.matchPatternOrExact(config.patterns, spec);
  if (match === undefined) return [];
  if (typeof match === 'string') return config.paths[match].map(p => resolve(config.base, p));
  const value = ts.matchedText(match, spec);
  return config.paths[ts.patternText(match)].map(p => resolve(config.base, p.replace('*', () => value)));
}

export function createResolver(project) {
  const fs = projectFiles(project);
  const { root, sourceRoot, isExternal, isFile } = fs;
  const configFor = configLookup(fs, project.tsconfig);
  const options = { moduleResolution: ts.ModuleResolutionKind.Bundler, allowJs: true };
  const cache = ts.createModuleResolutionCache(root, file => file, options);
  const host = { fileExists: isFile, readFile: () => undefined };

  function resolveCandidate(candidate, importer) {
    if (!contains(root, candidate)) return { resolved: relative(sourceRoot, candidate) };
    const { resolvedModule } = ts.resolveModuleName(candidate, importer, options, host, cache);
    if (resolvedModule) {
      const file = resolvedModule.resolvedFileName;
      if (!fs.isSource(file) || isExternal(file)) return { skip: true };
      return { resolved: relative(sourceRoot, file).split(sep).join('/') };
    }
    // 画像・スタイルなどは拡張子の許可リストで推測せず、実在を確認する。
    if (extname(candidate) && !fs.isSource(candidate) && isFile(candidate)) {
      return { skip: true };
    }
    return undefined;
  }

  const packages = packageResolver(fs);
  return function forFile(path) {
    const importer = resolve(sourceRoot, path);
    const directory = dirname(importer);
    const config = configFor(importer);
    return (raw, line) => {
      const spec = raw.split('?', 1)[0];
      if (spec.startsWith('.')) {
        const candidate = resolve(directory, spec);
        if (isExternal(candidate)) return { skip: true };
        return resolveCandidate(candidate, importer);
      }
      if (isAbsolute(spec) || /^(?:node:|file:|[a-z]:[\\/]|\\)/i.test(spec)) return;
      const candidates = aliasCandidates(config, spec);
      // 未ビルドの外部成果物も許す。内部への代替候補があれば先に実在を確かめる。
      if (candidates.length && candidates.every(isExternal)) return { skip: true };
      for (const candidate of candidates) {
        const result = resolveCandidate(candidate, importer);
        if (result) return result;
      }
      if (!candidates.length && config?.baseUrl) {
        const result = resolveCandidate(resolve(config.baseUrl, spec), importer);
        if (result) return result;
      }
      if (isBuiltin(spec)) return { skip: true };
      const shorthand = /^[@~]\//.test(spec) || spec.startsWith('#');
      const pkg = packages(spec, importer, candidates.length > 0);
      if (pkg?.file) {
        if (isExternal(pkg.file) || !fs.isSource(pkg.file)) return { skip: true };
        return { resolved: relative(sourceRoot, pkg.file).split(sep).join('/') };
      }
      if (pkg?.external) return { skip: true };
      if (!candidates.length && !shorthand && !pkg?.workspace) return;
      if (pkg?.workspace) {
        throw new Error(relative(root, importer) + ':' + line + ': 内部パッケージ ' + spec +
          ' の入口を解決できません（' + pkg.reason + '）。ビルド結果と externalPaths を確認してください。');
      }
      const setting = config ? relative(root, config.filename) : 'tsconfig.json / jsconfig.json がありません';
      throw new Error(relative(root, importer) + ':' + line + ': 別名 ' + raw + ' を解決できません（' + setting + '）。');
    };
  };
}
