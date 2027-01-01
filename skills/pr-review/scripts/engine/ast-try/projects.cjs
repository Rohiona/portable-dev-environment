"use strict"

const fs = require("node:fs")
const path = require("node:path")
const ts = require("typescript")

// The controller supplies a filtered, immutable text snapshot. Index it once.
// Only paths in these sets can reach readFileSync, including through references,
// extends, DIRS and aliases. Never follow links or inspect installed packages.
function indexSnapshot(root, includeJS = false) {
  if (!fs.lstatSync(root).isDirectory()) throw new Error("Expected a snapshot directory")
  const sources = new Set(), configs = new Set(), directories = new Set([root])
  for (const dir of directories) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const name = entry.name, file = path.join(dir, name)
      if (entry.isDirectory()) {
        if (!/^(node_modules|vendor|dist|build|coverage|\.next|\.git)$/i.test(name)) directories.add(file)
      } else if (entry.isFile()) {
        if (/\.(tsx?|[mc]ts)$/.test(name) || (includeJS && /\.(jsx?|[mc]js)$/.test(name))) sources.add(file)
        else if (name.endsWith(".json")) configs.add(file)
      }
    }
  }
  return { sources, configs, directories }
}

// Read only resolution settings. Ignore package-based extends, plugins, includes
// and other compiler options. A child's paths object replaces the inherited one.
function configReader(configs, readText = (file) => fs.readFileSync(file, "utf8")) {
  const cache = new Map()
  return function read(file, depth = 0) {
    if (!configs.has(file) || depth >= 32) return {}
    if (cache.has(file)) return cache.get(file)
    cache.set(file, {}) // Break cycles before following parent configs.
    const dir = path.dirname(file)
    const { config } = ts.readConfigFile(file, () => readText(file))
    const result = {}
    for (const parent of [config?.extends].flat()) {
      if (typeof parent !== "string" || !/^\.\.?\//.test(parent)) continue
      const target = path.resolve(dir, parent.endsWith(".json") ? parent : parent + ".json")
      Object.assign(result, read(target, depth + 1))
    }
    const { baseUrl, paths } = config?.compilerOptions || {}
    if (typeof baseUrl === "string") result.baseUrl = path.resolve(dir, baseUrl)
    if (paths && typeof paths === "object" && !Array.isArray(paths)) {
      result.pathsBasePath = dir
      result.paths = Object.fromEntries(Object.entries(paths).filter(
        ([, targets]) => Array.isArray(targets) && targets.every((t) => typeof t === "string"),
      ))
    }
    cache.set(file, result)
    return result
  }
}

// Expand only references shipped in TypeScript's standard library. Never
// discover library names or files from a snapshot's config or directives.
function addStandardLibs(files, sources) {
  const folder = path.dirname(ts.getDefaultLibFilePath({ target: ts.ScriptTarget.ES2022 }))
  const queue = new Set(["es2022.full"])
  for (const name of queue) {
    const key = path.join(folder, "lib." + name + ".d.ts")
    if (fs.realpathSync(key) !== key) throw new Error("Unexpected type declaration path")
    const source = fs.readFileSync(key, "utf8")
    for (const m of source.matchAll(/<reference lib="([a-z0-9.]+)"/g)) queue.add(m[1])
    sources.add(key)
    files.push(key)
  }
}

module.exports = function createProgram(root, dirs, strictNullChecks = false, selection = {}) {
  const { includeJS = false, includeTests = false, standardLibs = false } = selection
  const { sources, configs, directories } = indexSnapshot(root, includeJS)
  const selected = dirs.map((dir) => path.resolve(root, dir)).filter((dir) => directories.has(dir))
  const files = [...sources].filter((file) =>
    selected.some((dir) => file.startsWith(dir + path.sep)) &&
    (includeTests || !/__tests__|\.test\.|\.stories\./.test(path.relative(root, file))),
  ).sort()
  if (standardLibs) addStandardLibs(files, sources)
  const options = {
    noLib: true,
    allowJs: includeJS,
    strictNullChecks,
    skipLibCheck: true,
    jsx: ts.JsxEmit.Preserve,
    target: ts.ScriptTarget.ESNext,
    module: ts.ModuleKind.ESNext,
    moduleResolution: ts.ModuleResolutionKind.Bundler,
    noEmit: true,
    types: [],
  }
  const readFile = (p) => sources.has(p) ? fs.readFileSync(p, "utf8") : undefined
  const host = {
    fileExists: (p) => sources.has(p),
    directoryExists: (p) => directories.has(path.resolve(p)),
    readFile,
    getSourceFile(file, version) {
      const text = readFile(file)
      if (text !== undefined) return ts.createSourceFile(file, text, version, true)
    },
    getDefaultLibFileName: () => path.join(root, "lib.d.ts"),
    getCurrentDirectory: () => root,
    getCanonicalFileName: (p) => p,
    useCaseSensitiveFileNames: () => true,
    getNewLine: () => "\n",
    getDirectories: () => [],
    readDirectory: () => [],
    realpath: (p) => p,
    writeFile: () => {},
  }

  // Non-relative module lookups can be cached across ancestor directories.
  // Separate caches prevent one package's alias leaking into another package.
  function project(settings, fallback) {
    const opts = { ...options, ...settings }
    const cache = ts.createModuleResolutionCache(root, host.getCanonicalFileName, opts)
    const patterns = ts.tryParsePatterns(opts.paths || {})
    return (name, file) => {
      if (fallback && name.startsWith("@/") && !ts.matchPatternOrExact(patterns, name))
        return fallback(name, file)
      return ts.resolveModuleName(name, file, opts, host, cache)
    }
  }
  const fallback = project({ baseUrl: root, paths: { "@/*": ["./src/*"] } })
  const readConfig = configReader(configs), byDir = new Map()
  function nearest(dir) {
    if (!directories.has(dir)) return fallback
    if (byDir.has(dir)) return byDir.get(dir)
    const file = path.join(dir, "tsconfig.json")
    const resolve = configs.has(file) ? project(readConfig(file), fallback)
      : dir === root ? fallback : nearest(path.dirname(dir))
    byDir.set(dir, resolve)
    return resolve
  }
  host.resolveModuleNameLiterals = (literals, file) => {
    const resolve = nearest(path.dirname(file))
    return literals.map(({ text }) => resolve(text, file))
  }
  return ts.createProgram(files, options, host)
}

module.exports.indexSnapshot = indexSnapshot
module.exports.configReader = configReader
