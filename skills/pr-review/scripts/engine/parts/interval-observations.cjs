"use strict"

const { ts } = require("../ast-try/lib.cjs")
const { compactRefs } = require("./observation-refs.cjs")
const { parseChanges, skip } = require("./ts-guards.cjs")
const K = ts.SyntaxKind
const unwrap = n => n && ts.skipOuterExpressions(n)
const fn = n => n && (ts.isFunctionExpression(n) || ts.isArrowFunction(n) || ts.isFunctionDeclaration(n))
const declaration = (checker, id) => {
  let sym = ts.isShorthandPropertyAssignment(id.parent)
    ? checker.getShorthandAssignmentValueSymbol(id.parent)
    : checker.getSymbolAtLocation(id)
  if (sym?.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym)
  return sym?.declarations?.length === 1 ? sym.declarations[0] : undefined
}

// Describe a property of the callback's first argument, including a renamed binding.
function field(checker, node, parameter) {
  const parts = []
  let n = unwrap(node)
  while (ts.isPropertyAccessExpression(n)) {
    parts.unshift(n.name.text)
    n = unwrap(n.expression)
  }
  if (!ts.isIdentifier(n)) return
  let d = declaration(checker, n)
  while (d && ts.isBindingElement(d)) {
    const key = d.propertyName || d.name
    if (d.initializer || d.dotDotDotToken || !ts.isObjectBindingPattern(d.parent) || !ts.isIdentifier(key)) return
    parts.unshift(key.text)
    d = d.parent.parent
  }
  if (d === parameter && parts.length) return parts
}

function order(n) {
  n = unwrap(n)
  if (!ts.isBinaryExpression(n)) return
  switch (n.operatorToken.kind) {
    case K.LessThanEqualsToken: return [unwrap(n.left), unwrap(n.right)]
    case K.GreaterThanEqualsToken: return [unwrap(n.right), unwrap(n.left)]
  }
}

function nonNumeric(checker, node) {
  const type = checker.getTypeAtLocation(node)
  const flags = ts.TypeFlags.StringLike | ts.TypeFlags.BigIntLike | ts.TypeFlags.BooleanLike
  return (type.isUnion() ? type.types : [type]).some(t => t.flags & flags)
}

function interval(checker, call) {
  const member = call.expression
  if (!ts.isPropertyAccessExpression(member) || !["find", "findIndex", "filter", "some"].includes(member.name.text)) return
  const predicate = unwrap(call.arguments[0])
  if (!fn(predicate) || !predicate.parameters.length) return
  let body = predicate.body
  if (ts.isBlock(body)) {
    if (body.statements.length !== 1 || !ts.isReturnStatement(body.statements[0])) return
    body = body.statements[0].expression
  }
  const both = unwrap(body)
  if (!both || !ts.isBinaryExpression(both) || both.operatorToken.kind !== K.AmpersandAmpersandToken) return
  const a = order(both.left), b = order(both.right)
  if (!a || !b) return
  for (const [[left, x], [y, right]] of [[a, b], [b, a]]) {
    if (!ts.isIdentifier(x) || !ts.isIdentifier(y)) continue
    const variable = declaration(checker, x)
    if (!variable || variable !== declaration(checker, y) || ts.findAncestor(variable, n => n === predicate)) continue
    const low = field(checker, left, predicate.parameters[0]), high = field(checker, right, predicate.parameters[0])
    if (!low || !high || low.length !== high.length || low.at(-1) === high.at(-1)) continue
    if (low.slice(0, -1).some((key, i) => key !== high[i])) continue
    if ([left, x, right].some(part => nonNumeric(checker, part))) continue
    return { both, low, high, receiver: unwrap(member.expression) }
  }
}

// Resolve only local constants and direct calls. Matching field names in
// unrelated tables are not sufficient to connect a writer to a reader.
function constant(checker, n) {
  for (let depth = 0; depth < 8 && n && ts.isIdentifier(n); depth++) {
    const d = declaration(checker, n)
    if (!d || !ts.isVariableDeclaration(d) || !(d.parent.flags & ts.NodeFlags.Const)) break
    n = unwrap(d.initializer)
  }
  return n
}

function target(checker, call) {
  if (!call || !ts.isCallExpression(call)) return
  const callee = unwrap(call.expression)
  if (!ts.isIdentifier(callee) && !ts.isPropertyAccessExpression(callee)) return
  const d = declaration(checker, ts.isIdentifier(callee) ? callee : callee.name)
  const value = d && ts.isVariableDeclaration(d) ? unwrap(d.initializer) : d
  if (fn(value) && value.body) return value
}

function sameRead(checker, a, b, depth = 0) {
  if (depth > 12 || a.kind !== b.kind) return false
  const same = (l, r) => sameRead(checker, unwrap(l), unwrap(r), depth + 1)
  if (ts.isIdentifier(a)) {
    const d = declaration(checker, a)
    return !!d && d === declaration(checker, b)
  }
  if (ts.isPropertyAccessExpression(a)) return a.name.text === b.name.text && same(a.expression, b.expression)
  if (ts.isElementAccessExpression(a)) return same(a.expression, b.expression) && same(a.argumentExpression, b.argumentExpression)
  return false
}

function lookup(n, path) {
  for (const key of path) {
    if (!n || !ts.isObjectLiteralExpression(n)) return
    if (n.properties.some(x => ts.isSpreadAssignment(x) || ts.isComputedPropertyName(x.name))) return
    const matching = n.properties.filter(x => x.name?.text === key)
    if (matching.length !== 1) return
    const p = matching[0]
    n = ts.isPropertyAssignment(p) ? unwrap(p.initializer) : ts.isShorthandPropertyAssignment(p) ? p.name : null
  }
  return n
}

function assigned(statement) {
  const e = ts.isExpressionStatement(statement) && unwrap(statement.expression)
  if (e && ts.isBinaryExpression(e) && e.operatorToken.kind === K.EqualsToken) return e
}

function iterationBody(loop) {
  if (ts.isForOfStatement(loop) || ts.isForStatement(loop)) return loop.statement
  if (!ts.isExpressionStatement(loop) || !ts.isCallExpression(loop.expression)) return
  const member = loop.expression.expression
  if (!ts.isPropertyAccessExpression(member) || member.name.text !== "forEach") return
  const cb = loop.expression.arguments[0]
  if (fn(cb)) return cb.body
}

// The final pair of statements stores one interval and advances the
// shared lower bound. Resolve both ends back to the same upper-bound read.
function advance(checker, loop, table, range) {
  const body = iterationBody(loop)
  if (!body || !ts.isBlock(body) || body.statements.length < 2) return
  const write = body.statements.at(-2)
  const advance = assigned(body.statements.at(-1))
  if (!advance || !ts.isExpressionStatement(write)) return
  const put = assigned(write)
  const call = write.expression
  let row
  if (put && ts.isElementAccessExpression(put.left) && sameRead(checker, put.left.expression, table)) {
    row = unwrap(put.right)
  } else if (ts.isCallExpression(call) && call.arguments.length === 1 &&
      ts.isPropertyAccessExpression(call.expression) && call.expression.name.text === "push" &&
      sameRead(checker, call.expression.expression, table)) {
    row = unwrap(call.arguments[0])
  } else return
  const low = lookup(row, range.low), high = lookup(row, range.high)
  if (!low || !high || !ts.isIdentifier(low) || !sameRead(checker, low, advance.left)) return
  const cursor = declaration(checker, low)
  if (!cursor || !ts.isVariableDeclaration(cursor) || cursor.parent.parent.parent !== loop.parent || cursor.pos >= loop.pos) return
  const sum = unwrap(advance.right)
  if (!ts.isBinaryExpression(sum) || sum.operatorToken.kind !== K.PlusToken) return
  const step = unwrap(sum.right)
  if (!ts.isNumericLiteral(step) || !sameRead(checker, high, unwrap(sum.left))) return
  if (nonNumeric(checker, high) || nonNumeric(checker, sum)) return
  const delta = Number(step.text)
  if (Number.isFinite(delta) && delta > 0) return { high, advance, delta }
}

function gaps(checker, range, calls) {
  let table = range.receiver
  if (ts.isCallExpression(table)) {
    const member = table.expression
    if (!ts.isPropertyAccessExpression(member) || member.name.text !== "values" ||
        !ts.isIdentifier(member.expression) || member.expression.text !== "Object" ||
        declaration(checker, member.expression)) return []
    table = table.arguments[0]
  }
  if (!table || !ts.isIdentifier(table)) return []
  const param = declaration(checker, table)
  if (!param || !ts.isParameter(param) || !fn(param.parent)) return []
  const index = param.parent.parameters.indexOf(param)
  const seen = new Set(), found = []
  for (const call of calls.get(param.parent) || []) {
    if (call.arguments.some(ts.isSpreadElement)) continue
    const maker = target(checker, constant(checker, unwrap(call.arguments[index])))
    if (!maker || seen.has(maker) || !ts.isBlock(maker.body)) continue
    seen.add(maker)
    const stmts = maker.body.statements
    const ret = stmts.at(-1)
    if (!ret || !ts.isReturnStatement(ret) || !ret.expression || !ts.isIdentifier(ret.expression)) continue
    const result = declaration(checker, ret.expression)
    if (!result || !ts.isVariableDeclaration(result) || !(result.parent.flags & ts.NodeFlags.Const) ||
        !result.initializer || !(ts.isArrayLiteralExpression(result.initializer) ||
        ts.isObjectLiteralExpression(result.initializer))) continue
    for (const loop of stmts) {
      const match = advance(checker, loop, ret.expression, range)
      if (match) found.push({ ...match, call })
    }
  }
  return found
}

// Generate input pairs for testing, never execute the application here.
// Decimal offsets can disappear at the precision of the chosen example.
function examples(delta) {
  const half = Math.min(0.5, delta / 2)
  const pairs = [[10, 10 + half], [10 - half, 10]]
  if (delta > 1) pairs.push([10, 11])
  const valid = pairs.filter(([end, input]) => end < input && input < end + delta)
  if (!valid.length) return ""
  return "比較例は " + valid.map(([end, input]) => "上限 " + end + "・入力 " + input).join(" と ") + " です。"
}

module.exports = function intervalObservations(L, diff) {
  const checker = L.prog.getTypeChecker()
  const edits = parseChanges(diff), questions = [], ranges = [], calls = new Map()
  const ref = (node, i = L.line(node)) => "repo/" + L.rel(node.getSourceFile().fileName) + ":" + i
  function edited(node) {
    const sf = node.getSourceFile(), changed = edits.get(L.rel(sf.fileName))
    if (!changed) return
    const last = sf.getLineAndCharacterOfPosition(node.end).line + 1
    for (let i = L.line(node); i <= last; i++) if (changed.has(i)) return ref(node, i)
  }

  if (![...edits.values()].some(lines => lines.size)) return []
  // Either end can be unchanged. Find possible consumers first, then look
  // for their callers even when the edit was confined to the producer.
  const sources = L.srcs.filter(sf => !sf.isDeclarationFile && !skip(L.rel(sf.fileName)))
  const consumers = new Set()
  for (const sf of sources) {
    if (!sf.text.includes("&&") || !/(<=|>=)/.test(sf.text)) continue
    L.walk(sf, n => {
      if (!ts.isCallExpression(n)) return
      const range = interval(checker, n)
      if (!range) return
      ranges.push(range)
      const consumer = ts.findAncestor(n.parent, fn)
      if (consumer) consumers.add(consumer)
    })
  }
  for (const sf of consumers.size ? sources : []) {
    L.walk(sf, n => {
      if (!ts.isCallExpression(n) || !n.arguments.length) return
      const callee = target(checker, n)
      if (!consumers.has(callee)) return
      if (!calls.has(callee)) calls.set(callee, [])
      calls.get(callee).push(n)
    })
  }
  for (const range of ranges) {
    const changed = edited(range.both)
    if (changed) {
      questions.push({
        kind: "区間の両端",
        title: "範囲の検索で両端を含める条件",
        fact: "同じ入力を各要素の下限以上かつ上限以下で判定します（" + changed + "）。",
        ask: "境界とその前後で、一致する区間はそれぞれ何件ですか。両端を含めて隣同士が重なる場合、どちらを選ぶ仕様ですか。",
        sites: [{ ref: changed }], peers: [],
      })
    }
    for (const { high, advance, delta, call } of gaps(checker, range, calls)) {
      const rows = [high, advance, range.both]
      const sites = [...new Set(rows.map(edited).filter(Boolean))]
      if (!sites.length) continue
      const refs = [...new Set([...sites, ...rows.map(n => ref(n)), ref(call)])]
      questions.push({
        kind: "区間の隙間",
        title: "隣接する区間の間で一致しない入力",
        fact: "前の上限に " + delta + " を足して次の下限を決め、両端を含めて検索します（" + compactRefs(refs) + "）。",
        ask: "上限だけが小数の場合と入力だけが小数の場合を比べてください。区間の隙間に入ると何が返り、その後の処理は続きますか。" + examples(delta),
        sites: sites.map(ref => ({ ref })), peers: refs.filter(r => !sites.includes(r)),
      })
    }
  }
  return questions
}
