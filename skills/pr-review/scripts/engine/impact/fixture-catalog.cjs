"use strict"

// Resolve an explicit JSON import from the translation wrapper. Do not infer
// a catalog merely because a key or a literal occurs in another file.
const path = require("node:path")
const ts = require("typescript")
const { configReader, indexSnapshot } = require("../ast-try/projects.cjs")
const { reader } = require("../parts/translation-observations.cjs")

function locate(root, uses, gaps) {
  if (!uses.some((u) => u.lookup?.catalogs?.length)) return
  const index = indexSnapshot(root)
  const readConfig = configReader(index.configs)
  const read = reader(root, index), cache = new Map()
  const host = {
    fileExists: (f) => index.configs.has(f),
    directoryExists: (f) => index.directories.has(path.resolve(f)),
    readFile: () => undefined,
    realpath: (f) => f,
    getCurrentDirectory: () => root,
  }
  for (const { lookup } of uses) {
    if (!lookup?.catalogs) continue
    for (const file of lookup.catalogs) {
      const name = path.resolve(root, file.site.file)
      let dir = path.dirname(name)
      while (dir !== root && index.directories.has(dir) &&
             !index.configs.has(path.join(dir, "tsconfig.json"))) dir = path.dirname(dir)
      const options = { ...readConfig(path.join(dir, "tsconfig.json")),
        resolveJsonModule: true, moduleResolution: ts.ModuleResolutionKind.Bundler }
      const resolved = ts.resolveModuleName(file.from, name, options, host).resolvedModule?.resolvedFileName
      if (!resolved || !index.configs.has(resolved) || !resolved.endsWith(".json")) {
        gaps.add("利用先で読み込む辞書の参照先が未解決です。")
        continue
      }
      const rel = path.relative(root, resolved)
      if (!cache.has(rel)) {
        try {
          cache.set(rel, read(rel))
        } catch {
          cache.set(rel, new Map())
        }
      }
      const entry = cache.get(rel).get(JSON.stringify(lookup.key.split(".")))
      if (!entry) {
        gaps.add("辞書内で翻訳キーに対応する文字列が未解決です。")
        continue
      }
      file.resource = { file:rel, line:Number(entry.ref.split(":").at(-1)), value:entry.text }
    }
  }
}

module.exports = { locate }
