"use strict"

// Earlier context only. A name in the same file identifies where to read,
// not an equivalent computation, a matching input or a matching call.
const fs = require("node:fs")
const path = require("node:path")
const ts = require("typescript")
const { indexSnapshot } = require("../ast-try/projects.cjs")
const K = ts.SyntaxKind
const MAX_FILES = 64,
  MAX_BYTES = 8 * 1024 * 1024
const MAX_NODES = 4096,
  MAX_DEPTH = 64,
  MAX_ITEMS = 16
const missing = (reason) => ({ gaps: [reason] })
const topVariable = (n) =>
  ts.isVariableDeclaration(n) &&
  ts.isVariableStatement(n.parent.parent) &&
  ts.isSourceFile(n.parent.parent.parent)
const expressionOf = (d) => (ts.isFunctionDeclaration(d) ? d : ts.skipOuterExpressions(d.initializer))

// Retain ambiguity on either side, including overloads and duplicate names.
function declarations(sf) {
  const names = new Map()
  function add(d, eligible) {
    if (!d.name || !ts.isIdentifier(d.name)) return
    const key = d.name.text
    names.set(key, eligible && !names.has(key) ? d : undefined)
  }
  for (const s of sf.statements) {
    if (ts.isFunctionDeclaration(s)) add(s, s.body)
    if (ts.isVariableStatement(s)) {
      const list = s.declarationList
      for (const d of list.declarations) add(d, list.flags & ts.NodeFlags.Const && d.initializer)
    }
  }
  return names
}

function describe(d, file) {
  const sf = d.getSourceFile()
  const span = ts.isVariableDeclaration(d) && d.parent.declarations.length === 1 ? d.parent.parent : d
  const line = (n) => sf.getLineAndCharacterOfPosition(n.getStart(sf)).line + 1
  const end = sf.getLineAndCharacterOfPosition(span.end - 1).line + 1
  const scope = "before/" + file + ":" + line(span) + "-" + end
  const checks = new Set(),
    calls = new Map(),
    exits = new Set(),
    gaps = new Set()
  const root = expressionOf(d)
  let scanned = 0
  function record(set, at) {
    if (set.size < MAX_ITEMS) set.add(at)
    else gaps.add("変更前の行数が上限を超えた")
  }
  function visit(n, depth) {
    if (++scanned > MAX_NODES || depth > MAX_DEPTH) {
      gaps.add("変更前の探索が上限に達した")
      return
    }
    if (ts.isTypeNode(n)) return
    if ((ts.isFunctionLike(n) && n !== root) || ts.isClassLike(n)) {
      gaps.add("変更前の入れ子の関数やクラスは対象外")
      return
    }
    if (
      ts.isIfStatement(n) ||
      ts.isSwitchStatement(n) ||
      ts.isConditionalExpression(n) ||
      ts.isWhileStatement(n) ||
      ts.isDoStatement(n) ||
      (ts.isForStatement(n) && n.condition) ||
      (ts.isBinaryExpression(n) &&
        [K.AmpersandAmpersandToken, K.BarBarToken, K.QuestionQuestionToken].includes(n.operatorToken.kind))
    )
      record(checks, line(n))
    if (ts.isReturnStatement(n) || ts.isThrowStatement(n)) record(exits, line(n))
    if (ts.isArrowFunction(n) && !ts.isBlock(n.body)) record(exits, line(n.body))
    if (ts.isCallExpression(n)) {
      const expr = ts.skipOuterExpressions(n.expression)
      const name = ts.isIdentifier(expr)
        ? expr.text
        : ts.isPropertyAccessExpression(expr)
          ? expr.name.text
          : "?"
      if (name === "?") gaps.add("変更前の動的な呼び出し先が不明")
      if (name.length > 80) gaps.add("変更前の長い呼び出し名を省略")
      const at = line(n)
      if (calls.size < MAX_ITEMS) calls.set(at + ":" + name, { line: at, name: name.slice(0, 80) })
      else gaps.add("変更前の呼び出し数が上限を超えた")
    }
    ts.forEachChild(n, (child) => {
      visit(child, depth + 1)
      return scanned > MAX_NODES
    })
  }
  visit(root, 0)
  return { scope, checks: [...checks], calls: [...calls.values()], exits: [...exits], gaps: [...gaps] }
}

// Both JSX comparisons and the value slicer need the same bounded, local-only reader.
function createBeforeSource(beforeRoot) {
  if (!beforeRoot) return () => ({ absent: true })
  const root = path.resolve(beforeRoot)
  const previous = new Map()
  let sources,
    bytes = 0
  function load(file) {
    // The same immutable snapshot allowlist as the program loader. Reject
    // non-canonical names before joining, even if they would end up inside.
    if (
      typeof file !== "string" ||
      !/\.(tsx?|[mc]ts)$/.test(file) ||
      /\.d\.[cm]?ts$/.test(file) ||
      /[\x00-\x1f:\\]/.test(file) ||
      file.split("/").some((p) => !p || p === "." || p === "..")
    )
      return missing("変更前のパスが対象外")
    const full = path.join(root, file)
    try {
      sources ??= indexSnapshot(root).sources
      if (!sources.has(full)) return { absent: true }
      const size = fs.lstatSync(full).size
      if (size > 2 * 1024 * 1024 || bytes + size > MAX_BYTES)
        return missing("変更前のファイル容量が上限を超えた")
      bytes += size
      const sf = ts.createSourceFile(full, fs.readFileSync(full, "utf8"), ts.ScriptTarget.ESNext, true)
      if (sf.parseDiagnostics.length) return missing("変更前の構文が不明")
      return { sf }
    } catch {
      return missing("変更前のファイルを読み取れない")
    }
  }

  return (file) => {
    if (!previous.has(file)) {
      if (previous.size >= MAX_FILES) return missing("変更前のファイル数が上限を超えた")
      previous.set(file, load(file))
    }
    return previous.get(file)
  }
}

function createBefore(beforeRoot) {
  if (!beforeRoot) return () => undefined
  const read = createBeforeSource(beforeRoot)
  const names = new WeakMap(),
    summaries = new WeakMap()
  return function old(call, file) {
    const sf = call.getSourceFile()
    const source = sf.fileName.split(path.sep).join("/")
    if (typeof file !== "string" || (source !== file && !source.endsWith("/" + file)))
      return missing("変更後のファイルとパスが一致しない")
    if (sf.parseDiagnostics.length) return missing("変更後の構文が不明")
    if (!names.has(sf)) names.set(sf, declarations(sf))
    const d = ts.findAncestor(call, (n) => topVariable(n) || (ts.isFunctionDeclaration(n) && n.parent === sf))
    if (!d?.name || !ts.isIdentifier(d.name) || names.get(sf).get(d.name.text) !== d)
      return missing("変更後のトップレベルの関数・定数を一意に特定できない")
    const rootExpr = expressionOf(d)
    for (let p = call.parent; p && p !== d; p = p.parent) {
      if ((ts.isFunctionLike(p) && p !== rootExpr) || ts.isClassLike(p))
        return missing("入れ子の呼び出しに対応する変更前の範囲が不明")
    }
    const { sf: earlier, gaps } = read(file)
    if (!earlier) return gaps ? { gaps } : missing("変更前の同じファイルがないか対象外")
    if (!names.has(earlier)) names.set(earlier, declarations(earlier))
    const prior = names.get(earlier).get(d.name.text)
    if (!prior) return missing("変更前の同名の関数・定数を一意に特定できない")
    if (!summaries.has(prior)) summaries.set(prior, describe(prior, file))
    return summaries.get(prior)
  }
}

module.exports = { createBefore, createBeforeSource }
