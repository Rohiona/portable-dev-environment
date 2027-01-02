"use strict"

const fs = require("node:fs")
const path = require("node:path")
const ts = require("typescript")
const { context } = require("../impact/context.cjs")

const code = /\.(?:[cm]?[jt]s|[jt]sx)$/
const fn = (n) => n && ts.isFunctionLike(n) && !!n.body
const tag = (n) => ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)
const text = (n) => n ? n.getText() : ""

function nameOf(n) {
  if (ts.isSourceFile(n)) return ""
  if (fn(n)) {
    if (n.name) return text(n.name)
    const p = n.parent
    if (ts.isVariableDeclaration(p) || ts.isPropertyAssignment(p)) return text(p.name)
    if (ts.isCallExpression(p)) return text(p.expression) + "#" + p.arguments.indexOf(n)
    if (ts.isJsxExpression(p)) return text(p.parent.name)
    return ""
  }
  if (ts.isCallExpression(n) || ts.isNewExpression(n)) return text(n.expression)
  if (tag(n)) return text(n.tagName)
  if (ts.isIdentifier(n) || ts.isPrivateIdentifier(n)) return n.text
  if (
    ts.isStringLiteralLike(n) || ts.isNumericLiteral(n) || ts.isThrowStatement(n) ||
    ts.isBinaryExpression(n) || ts.isPropertyAccessExpression(n)
  ) return text(n)
  return text(n.name)
}

function lowerBound(lines, position) {
  let lo = 0, hi = lines.length
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if (lines[mid] < position) lo = mid + 1
    else hi = mid
  }
  return lo
}

// Git counts LF boundaries. TypeScript also counts lone CR, U+2028 and
// U+2029. Use Git's coordinates for both code and JSON, even for those files.
function lineNumbers(sf) {
  if (!/\r(?!\n)|[\u2028\u2029]/u.test(sf.text))
    return (pos) => sf.getLineAndCharacterOfPosition(pos).line + 1
  const newlines = []
  for (let i = 0; i < sf.text.length; i++) if (sf.text[i] === "\n") newlines.push(i)
  return (pos) => lowerBound(newlines, pos) + 1
}

function index({ root, tree, changes }, side, { node, edge }) {
  const paths = Object.keys(tree).sort()
  // Delta metadata never limits the compiler's program. Record syntax failures
  // even on changed files, instead of asking context() for changed sources.
  const ctx = paths.some((file) => code.test(file)) ? context({ root, files: [] }, side) : null
  const sources = new Map()
  for (const sf of ctx?.program.getSourceFiles() || []) {
    if (!ctx.inSnapshot(sf)) continue
    const file = ctx.file(sf)
    if (!Object.hasOwn(tree, file) || sources.has(file)) throw Error("Unexpected code file")
    sources.set(file, sf)
  }

  const calls = [], jsx = [], events = [], files = [], owners = new Map()
  const stats = { diagnostics: [], parsed: sources.size, jsonFiles: 0, functions: 0, directLines: 0 }
  for (const file of paths) {
    const lines = changes.get(file) || []
    stats.directLines += lines.length
    const fileId = node(null, file, "File", tree[file], 0, 0, 0, 0, changes.has(file))
    let sf = sources.get(file)
    if (code.test(file) && !sf) throw Error("Missing code file")
    if (!sf && file.endsWith(".json")) {
      const full = path.join(root, side, file)
      sf = ts.createSourceFile(full, fs.readFileSync(full, "utf8"), ts.ScriptTarget.JSON, true, ts.ScriptKind.JSON)
      stats.jsonFiles++
    }
    if (!sf) continue
    const valid = !sf.parseDiagnostics.length
    if (!valid) stats.diagnostics.push(file)
    // A recovered syntax tree still has locations. Do not infer bindings
    // from recovery nodes, and release JSON trees after indexing each file.
    const semantic = valid && sources.has(file)
    if (semantic) files.push(sf)
    const line = lineNumbers(sf)
    function visit(n, parent, owner) {
      const start = n.getStart(sf), stop = n.getEnd()
      const lo = line(start), hi = line(Math.max(start, stop - 1))
      const i = lowerBound(lines, lo)
      const kind = n === sf ? "SourceFile" : ts.SyntaxKind[n.kind]
      const label = nameOf(n)
      node(n, file, kind, label, lo, hi, start, stop, i < lines.length && lines[i] <= hi)
      if (n === sf) edge(fileId, n, "TREE")
      else edge(parent, n, "CHILD")
      if (semantic) {
        if (fn(n)) {
          stats.functions++
          edge(fileId, n, "DEFINES")
          if (owner !== sf) edge(owner, n, "NESTED")
          owner = n
        }
        if (ts.isCallExpression(n) || ts.isNewExpression(n)) {
          calls.push(n)
          owners.set(n, owner)
        } else if (tag(n)) {
          jsx.push(n)
          owners.set(n, owner)
        } else if ((ts.isJsxAttribute(n) || ts.isPropertyAssignment(n)) && /^on[A-Z]/.test(label)) {
          events.push(n)
          owners.set(n, owner)
        } else if (ts.isThrowStatement(n)) {
          edge(owner, n, "THROWS")
          owners.set(n, owner)
        }
      }
      ts.forEachChild(n, (child) => visit(child, n, owner))
      // The expression's ID exists only after its subtree has been emitted.
      if (semantic && ts.isReturnStatement(n) && n.expression) edge(owner, n.expression, "RETURNS")
    }
    visit(sf, null, sf)
  }
  Object.assign(stats, { calls: calls.length, jsx: jsx.length, events: events.length })
  return { ctx, files, calls, jsx, events, owners, stats }
}

module.exports = { index, fn, lineNumbers }
