"use strict"

const path = require("node:path")
const ts = require("typescript")
const createProgram = require("../ast-try/projects.cjs")

const expr = (n) => n && ts.skipOuterExpressions(n)
const raw = (n) => (n ? n.getText() : "")
const clean = (n) => raw(n).replace(/\s+/g, " ").trim()
function walk(node, visit) {
  if (visit(node) !== false)
    ts.forEachChild(node, (child) => {
      walk(child, visit)
    })
}
function line(node, last = false) {
  const sf = node.getSourceFile()
  return sf.getLineAndCharacterOfPosition(last ? node.getEnd() - 1 : node.getStart(sf)).line + 1
}

function context(spec, side) {
  const root = path.resolve(spec.root, side)
  const program = createProgram(root, ["."], true, {
    includeJS: true,
    includeTests: true,
    standardLibs: true,
  })
  const checker = program.getTypeChecker()
  const file = (n) => path.relative(root, n.getSourceFile().fileName)
  const inSnapshot = (n) => !!n && n.getSourceFile().fileName.startsWith(root + path.sep)
  const local = (n) => inSnapshot(n) && !n.getSourceFile().isDeclarationFile
  const changes = new Map(),
    changedSources = new Map()
  for (const change of spec.files) {
    const lines = [...change[side]].sort((a, b) => a - b)
    changes.set(change.path, lines)
    if (!lines.length) continue // No lines to enumerate on this side.
    const source = program.getSourceFile(path.join(root, change.path))
    if (!inSnapshot(source) || file(source) !== change.path) throw Error("Unavailable changed source")
    if (source.parseDiagnostics.length) throw Error("Unparsed changed source")
    changedSources.set(change.path, source)
  }

  // A large addition can touch every transfer on every line.
  function hit(node) {
    const lines = changes.get(file(node))
    if (!lines?.length) return false
    const start = line(node)
    let lo = 0,
      hi = lines.length
    while (lo < hi) {
      const mid = (lo + hi) >>> 1
      if (lines[mid] < start) lo = mid + 1
      else hi = mid
    }
    return lo < lines.length && lines[lo] <= line(node, true)
  }
  function symbol(n) {
    if (!n) return
    let s =
      ts.isShorthandPropertyAssignment(n.parent) && n.parent.name === n
        ? checker.getShorthandAssignmentValueSymbol(n.parent)
        : checker.getSymbolAtLocation(n)
    if (s?.flags & ts.SymbolFlags.Alias) s = checker.getAliasedSymbol(s)
    return s
  }
  const single = (s) => s?.valueDeclaration || (s?.declarations?.length === 1 ? s.declarations[0] : undefined)
  const declaration = (n) => single(symbol(n))
  return {
    side,
    program,
    checker,
    file,
    inSnapshot,
    local,
    changes,
    changed: new Set(changes.keys()),
    changedSources,
    hit,
    symbol,
    single,
    declaration,
  }
}

module.exports = { context, expr, raw, clean, walk, line }
