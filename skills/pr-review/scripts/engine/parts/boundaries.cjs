"use strict"

// Only the trusted local review profile supplies these rules. All project text
// comes from the two selected snapshots; no package or build plugin is loaded.
const fs = require("node:fs")
const path = require("node:path")
const ts = require("typescript")
const { indexSnapshot, configReader } = require("../ast-try/projects.cjs")
const within = (p, roots) => roots.some(root => p === root || p.startsWith(root + "/"))
const code = /\.(?:[cm]?[jt]s|[jt]sx)$/
const ignore = /(?:^|\/)(?:__tests__|__mocks__|tests?|e2e|stories|generated|mocks?)\/|\.(?:stories|test|spec|d)\.[cm]?[jt]sx?$/

function dependencies(file) {
  const items = []
  function visit(n) {
    let spec, form, bindings = []
    if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n)) {
      spec = n.moduleSpecifier
      const clause = n.importClause || n.exportClause
      const names = (clause?.namedBindings || clause)?.elements || []
      bindings = names.filter(x => !x.isTypeOnly).map(x => (x.propertyName || x.name).text)
      const type = n.isTypeOnly || clause?.isTypeOnly || (!clause?.name && names.length && !bindings.length)
      form = type ? "type" : "static"
    } else if (ts.isImportTypeNode(n) && ts.isLiteralTypeNode(n.argument)) {
      spec = n.argument.literal
      form = "type"
    } else if (ts.isImportEqualsDeclaration(n) && ts.isExternalModuleReference(n.moduleReference)) {
      spec = n.moduleReference.expression
      form = n.isTypeOnly ? "type" : "static"
    } else if (ts.isCallExpression(n) &&
      (n.expression.kind === ts.SyntaxKind.ImportKeyword || n.expression.text === "require")) {
      spec = n.arguments[0]
      form = "dynamic"
    }
    if (spec) items.push({ spec: ts.isStringLiteralLike(spec) ? spec.text : null, form, bindings,
      line: file.getLineAndCharacterOfPosition(spec.getStart(file)).line + 1 })
    ts.forEachChild(n, visit)
  }
  visit(file)
  return items
}

function scan(root, rules, changed) {
  const { sources, configs, directories } = indexSnapshot(root, true)
  const read = configReader(configs), options = new Map()
  const host = {
    fileExists: f => sources.has(f) || configs.has(f),
    directoryExists: d => directories.has(path.resolve(d)),
    readFile: f => configs.has(f) ? fs.readFileSync(f, "utf8") : undefined,
    getCurrentDirectory: () => root,
  }
  function settings(dir) {
    if (!directories.has(dir)) return {}
    if (!options.has(dir)) {
      const f = path.join(dir, "tsconfig.json")
      options.set(dir, configs.has(f) ? read(f) : dir === root ? {} : settings(path.dirname(dir)))
    }
    return options.get(dir)
  }
  const rows = [], coverage = { files: 0, changed: 0, unresolved: 0, unresolvedChanged: 0, unresolvedSites: [],
    dynamic: 0, exemptTypes: 0, failed: 0 }
  const scoped = []
  for (const file of [...sources].sort()) {
    const rel = path.relative(root, file)
    if (!code.test(rel) || ignore.test(rel)) continue
    const active = rules.filter(r => within(rel, r.from) && !within(rel, r.except || []) &&
      !(r.exceptNames || []).includes(path.basename(rel)))
    if (!active.length) continue
    scoped.push(rel)
    const content = fs.readFileSync(file, "utf8")
    const sf = ts.createSourceFile(file, content, ts.ScriptTarget.Latest, true)
    if (sf.parseDiagnostics.length) { coverage.failed++; continue }
    coverage.files++
    if (changed.has(rel)) coverage.changed++
    const opts = settings(path.dirname(file))
    const patterns = ts.tryParsePatterns(opts.paths || {})
    let emitted
    for (const { spec, form, bindings, line } of dependencies(sf)) {
      if (spec === null || !spec || /[\x00-\x1f\\]/.test(spec)) { coverage.dynamic++; continue }
      let target
      const bare = !spec.startsWith(".")
      if (!bare || ts.matchPatternOrExact(patterns, spec) != null || opts.baseUrl) {
        const resolved = ts.resolveModuleName(spec, file, {
          moduleResolution: ts.ModuleResolutionKind.Bundler, allowJs: true, ...opts,
        }, host).resolvedModule?.resolvedFileName
        if (sources.has(resolved)) target = path.relative(root, resolved)
        else if ((!bare || ts.matchPatternOrExact(patterns, spec) != null) &&
                 !/[?#]|\.(css|scss|svg|png|json|jpg|woff2?)$/.test(spec)) {
          coverage.unresolved++
          if (changed.has(rel)) {
            coverage.unresolvedChanged++
            if (coverage.unresolvedSites.length < 30) coverage.unresolvedSites.push(rel + ":" + line)
          }
        }
      }
      for (const rule of active) {
        const match = rule.packages ? bare && within(spec, rule.packages) : target && within(target, rule.to)
        if (!match || (rule.via && spec.startsWith(rule.via))) continue
        const members = rule.members?.filter(m => bindings.includes(m))
        if (members && !members.length) continue
        let mode = form
        if (mode === "static" && (rule.runtimeOnly || rule.allowTypes)) {
          if (!emitted) {
            const js = ts.transpileModule(content, { fileName: file, compilerOptions: {
              module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.Preserve,
              verbatimModuleSyntax: false,
            }, reportDiagnostics: true })
            if (js.diagnostics.length) { coverage.failed++; emitted = new Set([spec]) }
            else emitted = new Set(dependencies(ts.createSourceFile(file, js.outputText, ts.ScriptTarget.Latest, true))
              .map(x => x.spec))
          }
          if (!emitted.has(spec)) mode = "erased"
        }
        if ((mode === "type" || mode === "erased") &&
           (rule.runtimeOnly || (rule.allowTypes && target && within(target, rule.allowTypes)))) {
          coverage.exemptTypes++
          continue
        }
        const dest = target || spec
        const binding = (members || []).join(",")
        rows.push({ file: rel, line, target: dest, mode, binding, rule: rule.id,
          key: [rule.id, rel, dest, mode === "type" || mode === "erased" ? "type" : "value", binding] })
      }
    }
  }
  coverage.missingSources = [...new Set(rules.flatMap(r => r.from))].filter(p => !scoped.some(f => within(f,[p])))
  return { rows, coverage }
}
const input = JSON.parse(fs.readFileSync(0, "utf8"))
const base = path.resolve(process.argv[2])
const result = {}
for (const side of ["before","repo"]) result[side] = scan(path.join(base,side),input.rules,new Set(input.changed))
process.stdout.write(JSON.stringify(result))
