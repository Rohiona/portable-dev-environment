"use strict"

// Walk from each entry independently. A plugin attached to one build must not
// affect another build of the same source file.
const fs = require("node:fs")
const path = require("node:path")
const ts = require("typescript")
const { indexSnapshot, configReader } = require("../ast-try/projects.cjs")
const { buildOptions, line, walk } = require("./build-config.cjs")

function imports(source, warn) {
  const edges = []
  walk(source, (n) => {
    let spec
    if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n)) {
      const clause = n.importClause || n.exportClause
      const items = (clause?.namedBindings || clause)?.elements
      if (n.isTypeOnly || clause?.isTypeOnly ||
          (!clause?.name && items?.length && items.every((i) => i.isTypeOnly))) return
      spec = n.moduleSpecifier
    } else if (ts.isCallExpression(n) &&
        (n.expression.kind === ts.SyntaxKind.ImportKeyword || n.expression.text === "require")) {
      spec = n.arguments[0]
      if (!spec || !ts.isStringLiteralLike(spec)) warn(line(n), "動的な import / require")
    }
    if (spec && ts.isStringLiteralLike(spec) && !path.isAbsolute(spec.text) &&
        !/[\x00-\x1f\\]/.test(spec.text)) edges.push({ specifier: spec.text, line: line(spec) })
  })
  return edges
}

function trace(root, changed, compare) {
  const { sources, configs, directories } = indexSnapshot(root, true)
  const relative = (f) => f && f.startsWith(root + "/") ? path.relative(root, f) : null
  const warnings = new Map(), roots = [], packages = new Map(), scripts = new Map()
  const warn = (f) => (at, reason) => {
    if (!warnings.has(f)) warnings.set(f, new Set())
    warnings.get(f).add(relative(f) + ":" + at + "　" + reason)
  }
  const parse = (f) => ts.createSourceFile(f, fs.readFileSync(f, "utf8"), ts.ScriptTarget.ESNext, true)
  function nearest(dir, name) {
    for (; directories.has(dir); dir = path.dirname(dir)) {
      const file = path.join(dir, name)
      if (configs.has(file)) return file
      if (dir === root) break
    }
  }
  // Interpret a literal invocation only. Use all conventional routes as sources
  // of one module graph, so a shared dependency produces a single discrepancy.
  function nextRoots(config, at) {
    const dir = path.dirname(config)
    const routes = []
    for (const router of ["pages", "app"]) {
      const top = path.join(dir, router)
      const base = directories.has(top) ? top : path.join(dir, "src", router)
      if (!directories.has(base)) continue
      for (const f of sources) {
        if (!f.startsWith(base + "/") || !/\.[jt]sx?$/.test(f) || f.endsWith(".d.ts")) continue
        const names = path.relative(base, f).split("/")
        if (router === "app" && (names.some((n) => n.startsWith("_")) ||
          !/^(?:page|layout|route|loading|template|error|global-error|not-found|default)\.[jt]sx?$/.test(names.at(-1)))) continue
        routes.push(f)
      }
    }
    if (!routes.length) warn(config)(at, "Next.js の標準の入口が保存範囲にない")
    else roots.push({ target: routes.sort()[0], config, line: at, rules: [], routes })
  }
  for (const config of configs) {
    if (path.basename(config) !== "package.json") continue
    const dir = path.dirname(config), text = fs.readFileSync(config, "utf8")
    let pkg
    try { pkg = JSON.parse(text) } catch { warn(config)(1, "package.json を読めない"); continue }
    if (typeof pkg?.name === "string") packages.set(pkg.name, { dir, pkg })
    for (const [name, cmd] of Object.entries(pkg?.scripts || {})) {
      if (!/^build(?:$|:|-)/.test(name) || typeof cmd !== "string") continue
      const at = text.slice(0, text.indexOf(JSON.stringify(name))).split("\n").length
      if (/^(?:env\s+)?(?:[A-Za-z_]\w*=(?:"[\w./= -]+"|'[\w./= -]+'|[\w./=-]+)\s+)*next\s+build(?:\s+--[\w-]+)*$/.test(cmd.trim())) {
        nextRoots(config, at)
        continue
      }
      const match = /^(?:tsc(?:\s+[-\w./]+)*\s*&&\s*)?(node|tsx|ts-node|esbuild)\s+([./\w-]+\.[cm]?[jt]sx?)(?:\s|$)/.exec(cmd.trim())
      if (!match) {
        if (!/^tsc(?:\s+[-\w./]+)*$/.test(cmd.trim())) warn(config)(at, "未対応の build コマンド")
        continue
      }
      const target = path.resolve(dir, match[2])
      if (match[1] === "esbuild") roots.push({ target, config, line: at, rules: [] })
      else if (sources.has(target)) scripts.set(target, dir)
      else warn(config)(at, "ビルド用スクリプトが保存範囲にない")
    }
  }
  for (const config of sources) {
    if (!scripts.has(config) && !/(?:^|[._-])(?:esbuild|build|bundle)[._-]/i.test(path.basename(config))) continue
    const cwd = scripts.get(config) || path.dirname(nearest(path.dirname(config), "package.json") || config)
    const entries = buildOptions(parse(config), cwd, warn(config))
    if (!entries.length && scripts.has(config) && !warnings.has(config))
      warn(config)(1, "静的な entryPoints なし")
    for (const entry of entries) roots.push({ ...entry, config, manifest: path.join(cwd, "package.json") })
  }

  // Restrict the TS resolver's filesystem to the indexed blobs. Package imports
  // can additionally use a local workspace's explicit source entry.
  const readConfig = configReader(configs), projects = new Map(), cache = new Map()
  const host = {
    fileExists: (f) => sources.has(f) || configs.has(f),
    readFile: (f) => configs.has(f) ? fs.readFileSync(f, "utf8") : undefined,
    directoryExists: (dir) => directories.has(path.resolve(dir)),
    getCurrentDirectory: () => root,
  }
  function resolve(file, specifier, options = {}) {
    const result = ts.resolveModuleName(specifier, file, {
      moduleResolution: ts.ModuleResolutionKind.Bundler, allowJs: true, ...options,
    }, host).resolvedModule?.resolvedFileName
    return sources.has(result) || configs.has(result) ? result : null
  }
  function edges(file) {
    if (cache.has(file)) return cache.get(file)
    const tsconfig = nearest(path.dirname(file), "tsconfig.json")
    if (!projects.has(tsconfig)) {
      const opts = readConfig(tsconfig)
      projects.set(tsconfig, { opts, patterns: ts.tryParsePatterns(opts.paths || {}) })
    }
    const { opts, patterns } = projects.get(tsconfig)
    const result = imports(parse(file), warn(file)).map((item) => {
      const spec = item.specifier, local = /^\.\.?\//.test(spec)
      const mapped = ts.matchPatternOrExact(patterns, spec) != null
      let resolved = local || mapped || opts.baseUrl ? resolve(file, spec, opts) : null
      const workspace = packages.get(spec)
      if (!resolved && workspace) {
        const { dir, pkg } = workspace
        const entry = pkg.source || pkg.exports?.["."] || pkg.exports || pkg.module || pkg.main
        if (typeof entry === "string") resolved = resolve(file, path.resolve(dir, entry))
        if (!resolved) warn(file)(item.line, "ワークスペースの公開先が未確認")
      }
      const check = (local || mapped) && !/[?#]|\.(?:css|scss|json|svg|html|png|vue|svelte)$/.test(spec)
      const via = local ? "相対パス" : mapped ? "tsconfig の paths"
        : workspace ? "package.json" : resolved ? "baseUrl" : "未確認"
      return { ...item, resolved, check, via, tsconfig }
    })
    cache.set(file, result)
    return result
  }

  const builds = new Map(), relevant = new Set(), scanned = new Set()
  for (const start of roots) {
    const { config, target, rules } = start
    if (!relative(target)) { warn(config)(start.line, "入口が保存範囲外"); continue }
    scanned.add(config)
    const file = resolve(config, target)
    const key = JSON.stringify([relative(config), start.routes ? "next build" : relative(target)])
    const record = { config: relative(config), configLine: start.line, entry: relative(file || target) }
    if (start.routes) record.routes = start.routes.length
    const findings = new Map(), previous = new Map()
    const parents = new Map((start.routes || [file || target]).map((f) => [f, null]))
    if (!file) findings.set("entry", {
      ...record, kind: "entry", file: record.config, line: start.line, specifier: record.entry,
      expected: record.entry, resolved: null, tsconfig: null, chain: [],
    })
    const chain = (last) => {
      const files = []
      for (; last; last = parents.get(last)) files.push(relative(last))
      return files.reverse()
    }
    const setting = [relative(config), relative(start.manifest)].find((f) => changed.has(f))
    let affected = setting ? [setting] : null
    for (const current of parents.keys()) {
      if (!affected && changed.has(relative(current))) affected = chain(current)
      if (!sources.has(current)) continue
      scanned.add(current)
      for (const edge of edges(current)) {
        const { specifier, line, check, tsconfig, via } = edge
        const rule = rules.find((r) => specifier.startsWith(r.prefix))
        let resolved = edge.resolved, expected = null, kind = null
        if (!affected && tsconfig && changed.has(relative(tsconfig))) affected = chain(current).concat(relative(tsconfig))
        if (rule) {
          const base = path.join(rule.base, specifier.slice(rule.prefix.length))
          expected = base + rule.ext
          if (!relative(expected)) { warn(config)(rule.line, "保存範囲外の解決先"); continue }
          resolved ||= resolve(current, base)
          if (!sources.has(expected)) kind = "fixed-extension"
          else if (resolved && resolved !== expected) kind = "different"
        } else if (check && !resolved) kind = "unresolved"
        else if (!resolved && specifier.startsWith("@/")) warn(current)(line, "別名の解決規則が未確認")
        const next = expected && sources.has(expected) ? expected : resolved
        if (next && !parents.has(next)) parents.set(next, current)
        if (!kind && !compare?.get(key)?.findings.size) continue
        const id = JSON.stringify([relative(current), specifier])
        if (compare?.get(key)?.findings.has(id))
          previous.set(id, { line, expected: relative(expected), resolved: relative(resolved) })
        if (!kind) continue
        findings.set(id, {
          ...record, kind, file: relative(current), line, specifier,
          ...(start.routes ? { entry: chain(current)[0] } : {}),
          via: rule && !edge.resolved ? "拡張子を固定しない場合の候補" : via,
          configLine: rule?.line || start.line, chain: chain(current),
          expected: relative(expected), resolved: relative(resolved), tsconfig: relative(tsconfig),
        })
      }
    }
    if (affected) {
      if (start.routes) {
        record.entry = relative(config)
        warn(config)(start.line, "Next.js 標準の画面・ルートから静的に探索。独自設定と生成物は未確認")
      }
      relevant.add(config)
      for (const current of parents.keys()) relevant.add(current)
    }
    builds.set(key, { record, affected, findings, previous })
  }
  const notes = []
  for (const [file, messages] of warnings) {
    const manifest = nearest(path.dirname(file), "package.json")
    const dir = relative(path.dirname(manifest || file))
    if (relevant.has(file) || changed.has(relative(file)) ||
        (!scanned.has(file) && (!dir || [...changed].some((f) => f.startsWith(dir + "/")))))
      notes.push(...messages)
  }
  return { builds, warnings: notes }
}

function analyze(root, changed) {
  const after = trace(path.join(root, "repo"), changed)
  const before = trace(path.join(root, "before"), changed, after.builds)
  const entries = [], issues = []
  for (const key of new Set([...after.builds.keys(), ...before.builds.keys()])) {
    const a = after.builds.get(key), b = before.builds.get(key)
    if (!a?.affected && !b?.affected) continue
    entries.push({ ...(a || b).record, after: a?.affected, before: b?.affected })
    for (const id of new Set([...(a?.findings.keys() || []), ...(b?.findings.keys() || [])])) {
      const current = a?.findings.get(id), prior = b?.findings.get(id)
      const issue = current || prior
      const status = !a || !b ? "unknown" : !current ? "fixed" : prior ? "existing" : "new"
      if (status === "existing" &&
          ![issue.file, issue.resolved, issue.expected, issue.config, issue.tsconfig].some((f) => changed.has(f))) continue
      const reason = {
        entry: "ビルドの入口が保存範囲にない",
        "fixed-extension": "onResolve が拡張子を固定。指定先が保存範囲にない",
        different: "onResolve と通常の解決先が異なる",
        unresolved: issue.via + "から解決できない",
      }[issue.kind]
      issues.push({ ...issue, status, reason, side: current ? "repo" : "before",
        previous: current ? b?.previous.get(id) : undefined })
    }
  }
  return { entries, issues, warnings: [...new Set([...after.warnings, ...before.warnings])] }
}

const root = path.resolve(process.argv[2])
const changed = new Set(JSON.parse(fs.readFileSync(0, "utf8")))
process.stdout.write(JSON.stringify(analyze(root, changed)))
