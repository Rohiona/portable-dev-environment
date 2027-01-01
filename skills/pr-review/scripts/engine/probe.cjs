"use strict"

// Only the parent opens repository files. All guest execution, including the
// recorder and stubs, stays in a fresh QuickJS runtime for each invocation.
const path = require("node:path").posix
const ts = require("typescript")
const { configReader } = require("./ast-try/projects.cjs")
const { Scope, newQuickJSWASMModuleFromVariant } = require("quickjs-emscripten-core")
const variant = require("@jitl/quickjs-wasmfile-release-sync").default
const extensions = [".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"]
const record = (x) => x !== null && typeof x === "object" && !Array.isArray(x)
const identifier = (s) => typeof s === "string" && /^[$A-Z_a-z][$\w]*$/.test(s)
const validName = (s) => !!s && s.length <= 1024 && !/[\\\x00-\x1f]/.test(s) && !s.startsWith("/")
// A failure may name what stopped the run. Without it the caller can only guess
// which module, export or call to correct, and spends its retries blind.
class Failure extends Error {
  constructor(reason, detail) {
    super(reason)
    this.detail = detail
  }
}
function check(ok, reason = "invalid input", detail) {
  if (!ok) throw new Failure(reason, detail)
}
// Text from the review tree is data for the report. Keep it short and on one line.
const clip = (x, limit = 200) => String(x).replace(/[\x00-\x1f\x7f\u2028\u2029]+/g, " ").trim().slice(0, limit)

// Names the target must export for this import or re-export to link. "*" is a namespace.
function bindings(s) {
  const names = []
  if (ts.isImportDeclaration(s)) {
    const clause = s.importClause
    if (!clause) return names
    if (clause.name) names.push("default")
    const b = clause.namedBindings
    if (b && ts.isNamespaceImport(b)) names.push("*")
    if (b && ts.isNamedImports(b)) for (const e of b.elements) names.push((e.propertyName ?? e.name).text)
  } else if (ts.isExportDeclaration(s)) {
    const c = s.exportClause
    if (c && ts.isNamedExports(c)) for (const e of c.elements) names.push((e.propertyName ?? e.name).text)
    else names.push("*")
  }
  return names
}
// Report every unresolved import at once. One per attempt exhausts the script revisions.
// A mock is keyed by the specifier as written, so collect the names per specifier.
function unresolved() {
  const seen = new Map()
  return {
    add(file, name, names) {
      if (!seen.has(name)) seen.set(name, { name: clip(name), names: [], files: [], more: 0 })
      const row = seen.get(name)
      for (const n of names) if (!row.names.includes(n) && row.names.length < 16) row.names.push(clip(n, 60))
      if (row.files.includes(clip(file))) return
      if (row.files.length < 2) row.files.push(clip(file))
      else row.more++
    },
    list: () => [...seen.values()].slice(0, 16),
    get size() { return seen.size },
  }
}

function declaration({ entry, files, symbol }) {
  const file = ts.createSourceFile(entry, files[entry], ts.ScriptTarget.Latest, true)
  function assigned(n) {
    return (ts.isIdentifier(n) && n.text === symbol && ts.isAssignmentTarget(n)) || ts.forEachChild(n, assigned)
  }
  const isFunction = (e) => e && (ts.isArrowFunction(e) || ts.isFunctionExpression(e))
  const span = (n) => {
    const line = (p) => file.getLineAndCharacterOfPosition(p).line + 1
    return { from: line(n.getStart(file)), to: line(n.end - 1) }
  }
  for (const s of file.statements) {
    if (ts.isExportAssignment(s) && !s.isExportEquals && symbol === "default" && isFunction(s.expression))
      return span(s)
    if (!s.modifiers?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword)) continue
    if (ts.isFunctionDeclaration(s) && s.body) {
      const name = s.modifiers.some((m) => m.kind === ts.SyntaxKind.DefaultKeyword) ? "default" : s.name?.text
      if (name === symbol) return assigned(file) ? null : span(s)
    }
    if (ts.isVariableStatement(s) && s.declarationList.flags & ts.NodeFlags.Const) {
      for (const d of s.declarationList.declarations) {
        if (d.name.text === symbol && isFunction(d.initializer)) return span(d)
      }
    }
  }
  return null
}

function resolve(files, base, name) {
  check(validName(name), "invalid module path")
  if (!/^\.\.?\//.test(name)) return null
  const stem = path.join(path.dirname(base), name)
  check(!stem.startsWith("../") && stem !== "..", "invalid module path")
  const candidates = [stem]
  const ext = path.extname(stem)
  const sub = { ".js": [".ts", ".tsx"], ".jsx": [".tsx"], ".mjs": [".mts"], ".cjs": [".cts"] }[ext]
  if (sub) candidates.push(...sub.map((suffix) => stem.slice(0, -ext.length) + suffix))
  for (const suffix of extensions) candidates.push(stem + suffix)
  for (const suffix of extensions) candidates.push(path.join(stem, "index" + suffix))
  return candidates.find((p) => Object.hasOwn(files, p))
}

function resolver({ files, available = [], configs = {} }) {
  check(Array.isArray(available) && available.every((v) => typeof v === "string"))
  const paths = Object.assign(Object.create(null), files)
  const configNames = new Set()
  for (const name of available) {
    if (name.endsWith(".json")) configNames.add("/" + name)
    else paths[name] = true
  }
  const needed = new Set()
  const read = configReader(configNames, (absolute) => {
    const name = absolute.slice(1)
    if (Object.hasOwn(configs, name)) return configs[name]
    needed.add(name)
    return "{}"
  })
  function alias(file, name) {
    if (name.startsWith(".")) return null
    for (let dir = path.dirname("/" + file); ; dir = path.dirname(dir)) {
      const config = path.join(dir, "tsconfig.json")
      if (configNames.has(config)) {
        const opts = read(config)
        if (!opts.paths && !opts.baseUrl) return null
        const result = ts.resolveModuleName(name, "/" + file,
          { ...opts, moduleResolution: ts.ModuleResolutionKind.Bundler, allowJs: true }, {
            fileExists: (p) => p.startsWith("/") && Object.hasOwn(paths, p.slice(1)),
            readFile: () => undefined,
            getCurrentDirectory: () => "/",
          }).resolvedModule?.resolvedFileName
        if (result) return result.slice(1)
        break
      }
      if (dir === "/") break
    }
    return null
  }
  return { needed, lookup: (file, name) => resolve(paths, file, name) || alias(file, name) }
}

// Link the emitted JS, so type-only imports disappear and generated imports
// still require an explicit dependency. No search path or fallback loader.
function graph(input) {
  const { files, entry, mocks = {} } = input
  const { needed, lookup } = resolver(input)
  const modules = new Map()
  const edges = new Map()
  const stubs = new Map()
  const missing = unresolved()
  for (const [name, defs] of Object.entries(mocks)) {
    check(validName(name) && record(defs) && Object.keys(defs).length && Object.keys(defs).length <= 256)
    const id = ":stub" + stubs.size
    stubs.set(name, id)
    const lines = ['import { stub } from ":recorder"']
    for (const [symbol, spec] of Object.entries(defs)) {
      check(identifier(symbol) && record(spec) && Object.keys(spec).length === 1 &&
        (Object.hasOwn(spec, "return") || typeof spec.throw === "string"))
      const data = JSON.stringify([name, symbol, spec])
      lines.push(`const f${lines.length} = stub(${JSON.stringify(data)}); export { f${lines.length} as ${symbol} }`)
    }
    modules.set(id, lines.join("\n"))
    edges.set(id, new Map([[":recorder", ":recorder"]]))
  }

  function compile(file) {
    if (modules.has(file)) return
    const { outputText, diagnostics } = ts.transpileModule(files[file], {
      fileName: "input" + path.extname(file).replace(/^\.c/, "."),
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext,
        verbatimModuleSyntax: true, jsx: ts.JsxEmit.ReactJSX },
      reportDiagnostics: true,
    })
    check(!diagnostics.length && !outputText.includes("\0"), "transpile failed")
    modules.set(file, outputText)
    const links = new Map()
    edges.set(file, links)
    const js = ts.createSourceFile("input.js", outputText, ts.ScriptTarget.Latest)
    function visit(n) {
      check(n.kind !== ts.SyntaxKind.ImportKeyword && !ts.isMetaProperty(n) &&
        !(ts.isCallExpression(n) && n.expression.text === "require"), "unsupported module access")
      ts.forEachChild(n, visit)
    }
    visit(js)
    for (const s of js.statements) {
      if (!s.moduleSpecifier) continue
      const name = s.moduleSpecifier.text
      const real = lookup(file, name)
      const stub = stubs.get(name)
      if (!real && !stub) {
        missing.add(file, name, bindings(s))
        continue
      }
      check(!(real && stub), "mock masks source", { masked: [{ name: clip(name), names: [], files: [clip(file)], more: 0 }] })
      if (stub) {
        const b = s.importClause?.namedBindings
        check(!(b && ts.isNamespaceImport(b)) && !ts.isExportDeclaration(s), "unsupported mock binding")
      }
      links.set(name, real || stub)
      if (real && !Object.hasOwn(files, real)) needed.add(real)
      else if (real) compile(real)
    }
  }
  compile(entry)
  // The parent supplies the next layer first. Judge what stays unresolved on the complete graph.
  if (!needed.size) check(!missing.size, "missing dependency", { missing: missing.list() })
  return { modules, edges, needed: [...needed] }
}

// This function's source is compiled as a private guest module before the PR.
// Capture primitives before any guest changes to globals or prototypes. Store
// immutable snapshots at call time, without invoking getters or toJSON hooks.
function recorder() {
  const { getPrototypeOf, getOwnPropertyDescriptor, hasOwn, defineProperty, freeze } = Object
  const { parse, stringify } = JSON
  const { ownKeys } = Reflect
  const { isArray } = Array
  const { isFinite } = Number
  const proto = Object.prototype, str = String, Err = Error
  for (const fn of [function () {}, async function () {}, function* () {}, async function* () {}])
    defineProperty(getPrototypeOf(fn), "constructor", { value: undefined, configurable: false, writable: false })
  delete globalThis.eval
  delete globalThis.Function
  delete globalThis.Atomics
  delete globalThis.SharedArrayBuffer

  let calls = "", logs = "", count = 0, recording = 0
  function json(v, depth = 0) {
    if (v === null || typeof v === "string" || typeof v === "boolean" || isFinite(v)) return stringify(v)
    if (typeof v !== "object" || depth > 32) throw new Err()
    const array = isArray(v)
    if (!array && getPrototypeOf(v) !== proto && getPrototypeOf(v) !== null) throw new Err()
    const keys = ownKeys(v)
    if (array && keys.length !== v.length + 1) throw new Err()
    let out = array ? "[" : "{"
    for (let i = 0; i < keys.length; i++) {
      const k = keys[i]
      if (array && k === "length") continue
      const d = getOwnPropertyDescriptor(v, k)
      if (typeof k !== "string" || !d.enumerable || !hasOwn(d, "value") || (array && k !== str(i))) throw new Err()
      out += (i ? "," : "") + (array ? "" : stringify(k) + ":") + json(d.value, depth + 1)
      if (out.length > 262144) throw new Err()
    }
    return out + (array ? "]" : "}")
  }
  function start() {
    // A failed recording remains invalid even if the target catches the error.
    if (++recording !== 1 || ++count > 256) throw new Err()
  }
  const capture = (level) => (...args) => {
    start()
    let text = ""
    for (let i = 0; i < args.length; i++) {
      const x = args[i]
      text += (i ? " " : "") + (x && typeof x === "object" && !(x instanceof Err) ? json(x) : str(x))
    }
    logs += (logs ? "," : "") + json({ level, text })
    recording--
  }
  defineProperty(globalThis, "console", {
    value: freeze({ log: capture("log"), warn: capture("warn"), error: capture("error") }),
  })
  function stub(data) {
    const { 0: module, 1: symbol, 2: spec } = parse(data)
    const threw = hasOwn(spec, "throw")
    return (...args) => {
      start()
      calls += (calls ? "," : "") + json({ module, symbol, args, threw })
      recording--
      if (threw) throw new Err(spec.throw)
      return parse(data)[2].return
    }
  }
  function finish(value, watch, recordArgs, ...args) {
    const result = watch && value === undefined ? "null" : json(value)
    const after = recordArgs ? ',"args":' + json(args) : ""
    if (recording || result.length + after.length + logs.length + calls.length > 262144) throw new Err()
    return '{"value":' + result + after + ',"calls":[' + calls + '],"logs":[' + logs + "]}"
  }
  return { stub, finish, parse }
}

function run(qjs, { modules, edges }, { entry, symbol, files, watch }, args, recordArgs = false) {
  return Scope.withScope((scope) => {
    const deadline = performance.now() + 500
    const rt = scope.manage(qjs.newRuntime({
      memoryLimitBytes: 16 * 1024 * 1024, maxStackSizeBytes: 256 * 1024,
      interruptHandler: () => performance.now() >= deadline,
    }))
    const vm = scope.manage(rt.newContext())
    const take = (r, why) => {
      if (r.error) {
        scope.manage(r.error)
        throw new Failure(why)
      }
      return scope.manage(r.value)
    }
    function settle(h, reason) {
      const jobs = rt.executePendingJobs(256)
      if (jobs.error) {
        scope.manage(jobs.error)
        throw new Failure("job failed")
      }
      check(!rt.hasPendingJob() && performance.now() < deadline, "execution limit")
      const state = vm.getPromiseState(h)
      check(state.type !== "pending", "pending promise")
      return state.notAPromise ? h : take(state, reason)
    }
    const helper = take(vm.evalCode(`export const { stub, finish, parse } = (${recorder})()`,
      ":recorder", { type: "module" }), "runtime failed")
    const parse = scope.manage(vm.getProp(helper, "parse"))
    const finish = scope.manage(vm.getProp(helper, "finish"))
    const values = args.map((arg) => {
      const text = scope.manage(vm.newString(JSON.stringify(arg)))
      return take(vm.callFunction(parse, vm.undefined, text), "invalid argument")
    })
    const loaded = []
    const denied = { error: new Error("unknown dependency") }
    rt.setModuleLoader((id) => {
      if (Object.hasOwn(files, id)) loaded.push(id)
      return modules.get(id) ?? denied
    }, (base, name) => base === ":root" && name === ":entry" ? entry : edges.get(base)?.get(name) ?? denied)
    // A top-level await turns the namespace into a promise. Re-export only
    // the target so an unrelated "then" export cannot substitute a value.
    const root = `export { ${symbol} as target } from ":entry"`
    const mod = take(vm.evalCode(root, ":root", { type: "module" }), "module failed")
    rt.removeModuleLoader()
    const exports = settle(mod, "module failed")
    const target = scope.manage(vm.getProp(exports, "target"))
    check(vm.typeof(target) === "function", "missing exported function")
    const result = settle(take(vm.callFunction(target, vm.undefined, values), "target failed"), "target rejected")
    const snapshots = recordArgs ? [vm.true, ...values] : []
    const out = take(vm.callFunction(finish, vm.undefined, result, watch ? vm.true : vm.false, ...snapshots),
      "non-JSON value or recording failed")
    check(!rt.hasPendingJob() && performance.now() < deadline, "execution limit")
    return { ...JSON.parse(vm.getString(out)), loaded,
      ...(watch && vm.typeof(result) === "undefined" ? { returnedVoid: true } : {}) }
  })
}

async function readInput() {
  let raw = ""
  process.stdin.setEncoding("utf8")
  for await (const part of process.stdin) {
    raw += part
    check(raw.length <= 4 * 1024 * 1024)
  }
  const input = JSON.parse(raw, (_, v) => {
    check(typeof v !== "number" || Number.isFinite(v))
    return v
  })
  const { files, cases } = input
  check(record(files) && Object.keys(files).length <= 64)
  let bytes = 0
  for (const [name, text] of Object.entries(files)) {
    check(validName(name) && !name.startsWith("../") && path.normalize(name) === name &&
      extensions.includes(path.extname(name)) && typeof text === "string")
    bytes += Buffer.byteLength(text)
  }
  check(bytes <= 512 * 1024 && Array.isArray(cases) && cases.length && cases.length <= 8)
  for (const c of cases) check(record(c) && Array.isArray(c.args) && c.args.length <= 64)
  return input
}

const quickJS = () => newQuickJSWASMModuleFromVariant(variant)

async function probe(input) {
  const { entry, files, symbol, cases, mocks = {} } = input
  check(typeof entry === "string" && Object.hasOwn(files, entry) && identifier(symbol) && record(mocks))
  const sources = graph(input)
  // Request the next layer from the parent. No code runs with a partial graph.
  if (sources.needed.length) return { needed: sources.needed }
  const qjs = await quickJS()
  const results = cases.map((c) => run(qjs, sources, input, c.args))
  return { results, declaration: declaration(input), runtime: "quickjs-wasm" }
}

async function main(action) {
  try {
    const result = await action(await readInput())
    if (result.needed) check(result.needed.length <= 64, "too many dependencies")
    const response = JSON.stringify({ ok: true, ...result })
    check(Buffer.byteLength(response) <= 256 * 1024, "output limit")
    process.stdout.write(response)
  } catch (e) {
    const known = e instanceof Failure
    const response = { ok: false, error: known ? e.message : "probe failed" }
    if (known && e.detail !== undefined) response.detail = e.detail
    process.stdout.write(JSON.stringify(response))
  }
}

if (require.main === module) main(probe)
module.exports = { main, check, record, resolver, graph, quickJS, run, bindings, unresolved, clip }
