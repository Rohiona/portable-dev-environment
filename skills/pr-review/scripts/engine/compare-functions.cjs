"use strict"

// Execute two declaration slices, never the surrounding application. TypeScript
// resolves lexical bindings in memory. Only probe.cjs executes guest code.
const ts = require("typescript")
const { main, check, record, resolver, graph, quickJS, run, clip } = require("./probe.cjs")

const isFunction = (n) => n && (ts.isFunctionExpression(n) || ts.isArrowFunction(n))
const isConst = (list) => (list.flags & ts.NodeFlags.BlockScoped) === ts.NodeFlags.Const
const builtins = new Set((
  "undefined NaN Infinity Object Array Number Boolean String BigInt Symbol Math JSON RegExp Date " +
  "Map Set WeakMap WeakSet Promise Error TypeError RangeError SyntaxError ReferenceError " +
  "parseInt parseFloat isNaN isFinite encodeURI decodeURI encodeURIComponent decodeURIComponent console"
).split(" "))

function single(symbol) {
  check(symbol?.declarations?.length === 1, "missing or ambiguous declaration")
  return symbol.declarations[0]
}

function binding(file, text) {
  // Each file has its own program so non-module helpers cannot see unrelated
  // scripts. Imports are followed explicitly and only when used at runtime.
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true)
  const program = ts.createProgram([file], { noResolve: true, noLib: true, types: [], allowJs: true }, {
    fileExists: (p) => p === file, readFile: () => undefined,
    getSourceFile: (p) => p === file ? source : undefined,
    getDefaultLibFileName: () => "", getCurrentDirectory: () => "/",
    getCanonicalFileName: (p) => p, useCaseSensitiveFileNames: () => true, getNewLine: () => "\n",
  })
  const checker = program.getTypeChecker()
  check(!source.parseDiagnostics.length && !source.bindDiagnostics.length && !source.isDeclarationFile,
    "invalid source")
  const resolve = (n) => checker.resolveName(n.text, n, ts.SymbolFlags.Value, false)
  // A const binding does not make its contents immutable. Reject direct
  // writes, including those in surrounding statements that will be omitted.
  const writes = new Set()
  function write(n) {
    let base = ts.skipOuterExpressions(n)
    while (ts.isPropertyAccessExpression(base) || ts.isElementAccessExpression(base))
      base = ts.skipOuterExpressions(base.expression)
    if (ts.isIdentifier(base)) for (const d of resolve(base)?.declarations || []) writes.add(d)
  }
  function collect(n) {
    if (ts.isAssignmentTarget(n)) write(n)
    if (ts.isDeleteExpression(n)) write(n.expression)
    if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression)) {
      const method = n.expression.name.text
      if (/^(push|pop|shift|unshift|splice|sort|reverse|fill|copyWithin|add|set|clear|delete)$/.test(method))
        write(n.expression.expression)
      if (/^(assign|defineProperty|defineProperties|setPrototypeOf)$/.test(method) && n.arguments.length)
        write(n.arguments[0])
    }
    ts.forEachChild(n, collect)
  }
  ts.forEachChild(source, collect)
  return { source, resolve, writes, checker }
}

function target({ source, resolve }, { name, from, to }) {
  const line = (p) => source.getLineAndCharacterOfPosition(p).line + 1
  for (const s of source.statements) {
    if (line(s.getStart(source)) !== from || line(s.end - 1) !== to) continue
    let d
    if (ts.isFunctionDeclaration(s) && s.body) d = s
    else if (ts.isVariableStatement(s) && isConst(s.declarationList) &&
        s.declarationList.declarations.length === 1 && isFunction(s.declarationList.declarations[0].initializer))
      d = s.declarationList.declarations[0]
    if (d?.name && ts.isIdentifier(d.name) && d.name.text === name && single(resolve(d.name)) === d) return d
  }
  check(false, "function declaration does not match")
}

// Do not run module-level calls, constructors, accessors or other setup just
// because a helper references a constant. Keep data and function definitions.
function constant(n) {
  if (isFunction(n) || ts.isTypeNode(n)) return
  check(!ts.isCallExpression(n) && !ts.isNewExpression(n) && !ts.isTaggedTemplateExpression(n) &&
    !ts.isClassExpression(n) && !ts.isAccessor(n) && !ts.isMethodDeclaration(n) &&
    !ts.isAwaitExpression(n) && !ts.isDeleteExpression(n) && !ts.isAssignmentTarget(n), "unsupported initializer")
  ts.forEachChild(n, constant)
}

function slice(spec, moduleFor, { lookup, needed }) {
  const entry = spec.file, files = Object.create(null), selections = new Map()
  const symbol = "__comparison_target__"
  function follow(file, item, statement) {
    const name = ts.isImportClause(item) ? "default" : (item.propertyName || item.name).text
    const next = lookup(file, statement.moduleSpecifier.text)
    if (!next && needed.size) return
    check(next, "missing dependency",
      { missing: [{ name: clip(statement.moduleSpecifier.text), names: [clip(name, 60)], files: [clip(file)], more: 0 }] })
    const dep = moduleFor(next)
    if (!dep) {
      needed.add(next)
      return
    }
    const { source, checker } = dep
    check(source.symbol, "missing export")
    const exported = checker.getExportsOfModule(source.symbol).find((s) => s.name === name)
    select(next, single(exported))
  }

  function select(file, d) {
    const { source, resolve, writes } = moduleFor(file)
    if (!selections.has(file)) selections.set(file, new Map())
    const keep = selections.get(file)
    if (keep.has(d)) return
    check(!(d.flags & ts.NodeFlags.Ambient), "ambient declaration")
    check(!writes.has(d), "mutable binding")
    // Emit only the referenced binding, even if other imports/exports on the
    // same line would pull in additional dependencies.
    if (ts.isImportSpecifier(d) || ts.isImportClause(d) || ts.isExportSpecifier(d)) {
      const clause = ts.isImportSpecifier(d) ? d.parent.parent : d
      const s = ts.isExportSpecifier(d) ? d.parent.parent : clause.parent
      check(!d.isTypeOnly && !clause.isTypeOnly && !s.isTypeOnly, "type-only dependency")
      const item = ts.isImportClause(d) ? d.name.getText() : "{ " + d.getText() + " }"
      const prefix = ts.isExportSpecifier(d) ? "export " : "import "
      keep.set(d, prefix + item + (s.moduleSpecifier ? " from " + s.moduleSpecifier.getText() : ""))
      if (s.moduleSpecifier) follow(file, d, s)
      else select(file, single(resolve(d.propertyName || d.name)))
      return
    }
    let statement = d, text = d.getText()
    if (ts.isVariableDeclaration(d)) {
      statement = d.parent.parent
      check(ts.isVariableStatement(statement) && isConst(d.parent) &&
        ts.isIdentifier(d.name) && d.initializer, "unsupported variable")
      constant(d.initializer)
      const exported = statement.modifiers?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword)
      text = (exported ? "export const " : "const ") + text
    } else check((ts.isFunctionDeclaration(d) && d.body) ||
      (ts.isExportAssignment(d) && !d.isExportEquals &&
        (isFunction(d.expression) || ts.isIdentifier(d.expression))), "unsupported declaration")
    check(statement.parent === source, "not a top-level declaration")
    keep.set(d, text)
    function visit(n) {
      if (ts.isTypeNode(n)) return
      check(n.kind !== ts.SyntaxKind.ThisKeyword, "requires receiver")
      if (ts.isIdentifier(n) && !(ts.isPropertyAccessExpression(n.parent) && n.parent.name === n) &&
          (ts.isExpressionNode(n) || ts.isShorthandPropertyAssignment(n.parent) || ts.isExportAssignment(n.parent))) {
        const ref = resolve(n)
        if (!ref?.declarations?.length) check(builtins.has(n.text), "unresolved reference")
        else {
          const dep = single(ref)
          if (dep.pos < d.pos || dep.end > d.end) select(file, dep)
        }
      }
      ts.forEachChild(n, visit)
    }
    visit(d)
  }
  const root = target(moduleFor(entry), spec)
  select(entry, root)
  for (const [file, keep] of selections) {
    files[file] = [...keep].sort(([a], [b]) => a.pos - b.pos).map(([, s]) => s + ";\n").join("")
  }
  files[entry] += "export { " + root.name.getText() + " as " + symbol + " }\n"
  return { files, entry, symbol, watch: true }
}

async function compare(input) {
  const { left, right, files, cases, configs = {}, available = [] } = input
  check(record(configs) && Object.keys(input).every((k) =>
    ["left", "right", "files", "cases", "configs", "available"].includes(k)))
  for (const s of [left, right]) check(record(s) && Object.keys(s).length === 4 &&
    typeof s.file === "string" && Object.hasOwn(files, s.file) && typeof s.name === "string" &&
    Number.isInteger(s.from) && Number.isInteger(s.to))
  check(left.file !== right.file || left.name !== right.name, "same function")
  check(cases.every((c) => Object.keys(c).length === 1))
  const modules = new Map()
  function moduleFor(name) {
    if (!Object.hasOwn(files, name)) return
    if (!modules.has(name)) modules.set(name, binding(name, files[name]))
    return modules.get(name)
  }
  const links = resolver(input)
  const plans = [left, right].map((s) => slice(s, moduleFor, links))
  if (links.needed.size) return { needed: [...links.needed] }
  const graphs = plans.map((plan) => graph({ ...plan, available, configs }))
  check(graphs.every((g) => !g.needed.length), "incomplete dependency graph")
  const qjs = await quickJS()
  const results = plans.map((plan, i) => cases.map((c) => run(qjs, graphs[i], plan, c.args, true)))
  return { left: results[0], right: results[1], runtime: "quickjs-wasm" }
}

module.exports = compare
module.exports.binding = binding
if (require.main === module) main(compare)
