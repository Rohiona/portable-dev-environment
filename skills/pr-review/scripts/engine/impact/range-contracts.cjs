"use strict"

const ts = require("typescript")
const { expr, walk, line } = require("./context.cjs")
const { isConst, member, property, pathBinding } = require("./decisions.cjs")
const K = ts.SyntaxKind
const testFile = /(?:^|\/)(?:__tests__|tests?|fixtures?|mocks?|e2e)\/|(?:^|[./])(?:spec|test|stories)\.[^.]+$/i
const sync = (n) => n && ts.isFunctionLike(n) && n.body && !n.asteriskToken &&
  !n.modifiers?.some((m) => m.kind === K.AsyncKeyword)
const binary = (n, kind) => n && ts.isBinaryExpression(n) && n.operatorToken.kind === kind

// Const aliases and imports retain declaration identity within this program.
function resolve(ctx, node, via = []) {
  let n = expr(node)
  const seen = new Set()
  while (n && ts.isIdentifier(n)) {
    const d = ctx.declaration(n)
    if (!isConst(d)) break
    if (!ctx.local(d) || d.getSourceFile().parseDiagnostics.length || seen.has(d)) return
    seen.add(d)
    via.push(d)
    n = expr(d.initializer)
  }
  return n
}

function target(ctx, call) {
  if (!call || !ts.isCallExpression(call) || call.questionDotToken || call.arguments.some(ts.isSpreadElement)) return
  let fn = resolve(ctx, call.expression)
  if (fn && (ts.isIdentifier(fn) || ts.isPropertyAccessExpression(fn)))
    fn = ctx.declaration(ts.isIdentifier(fn) ? fn : fn.name)
  if (fn && isConst(fn)) fn = expr(fn.initializer)
  if (sync(fn) && ctx.local(fn) && !fn.getSourceFile().parseDiagnostics.length) return fn
}

// Track visible changes to a cursor, a table parameter or the value travelling
// through a chain of immutable local aliases. Calls into unknown code may still
// mutate a collection, so a route does not establish runtime adjacency.
function writeTarget(n) {
  if (ts.isAssignmentExpression(n)) return n.left
  if ((ts.isPrefixUnaryExpression(n) || ts.isPostfixUnaryExpression(n)) &&
      [K.PlusPlusToken, K.MinusMinusToken].includes(n.operator)) return n.operand
  if (ts.isDeleteExpression(n)) return n.expression
  if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) &&
      ["splice", "push", "pop", "shift", "unshift", "fill", "copyWithin"].includes(n.expression.name.text))
    return n.expression.expression
}

function trackWrite(ctx, writes, n) {
  let target = expr(writeTarget(n))
  while (member(target)) target = expr(target.expression)
  if (!target || !ts.isIdentifier(target)) return
  const chain = []
  const root = resolve(ctx, target, chain)
  if (root && ts.isIdentifier(root)) chain.push(ctx.declaration(root))
  for (const d of chain) {
    if (!d) continue
    if (!writes.has(d)) writes.set(d, [])
    writes.get(d).push(n)
  }
}

function sameRead(ctx, a, b) {
  a = expr(a)
  b = expr(b)
  if (a.kind !== b.kind) return false
  if (ts.isIdentifier(a)) {
    const d = ctx.declaration(a)
    return !!d && d === ctx.declaration(b)
  }
  if (ts.isPropertyAccessExpression(a))
    return a.name.text === b.name.text && sameRead(ctx, a.expression, b.expression)
  if (ts.isElementAccessExpression(a))
    return sameRead(ctx, a.expression, b.expression) && sameRead(ctx, a.argumentExpression, b.argumentExpression)
  return ts.isLiteralExpression(a) && a.text === b.text
}

function numeric(ctx, n) {
  const type = ctx.checker.getTypeAtLocation(n)
  // Unresolved dependencies often give 'any'. Keep the arithmetic conditional.
  const possible = ts.TypeFlags.NumberLike | ts.TypeFlags.Any | ts.TypeFlags.Unknown
  return (type.isUnion() ? type.types : [type]).every((t) => t.flags & possible)
}

function field(ctx, n, parameter) {
  const fields = []
  while (member(n)) {
    const key = property(n)
    if (key == null) return
    fields.unshift(key)
    n = expr(n.expression)
  }
  if (!ts.isIdentifier(n)) return
  const binding = pathBinding(ctx.declaration(n))
  if (binding?.d === parameter) return binding.parts.concat(fields)
}

function order(n) {
  n = expr(n)
  if (!ts.isBinaryExpression(n)) return
  const l = expr(n.left), r = expr(n.right)
  switch (n.operatorToken.kind) {
    case K.LessThanToken: return [l, r, false]
    case K.LessThanEqualsToken: return [l, r, true]
    case K.GreaterThanToken: return [r, l, false]
    case K.GreaterThanEqualsToken: return [r, l, true]
  }
}

function reader(ctx, call) {
  const m = call.expression
  if (!ts.isPropertyAccessExpression(m) || !["find", "findIndex", "filter", "some"].includes(m.name.text)) return
  const predicate = expr(call.arguments[0])
  if (!sync(predicate) || !predicate.parameters.length || predicate.parameters[0].dotDotDotToken) return
  let check = expr(predicate.body)
  if (ts.isBlock(check)) {
    if (check.statements.length !== 1 || !ts.isReturnStatement(check.statements[0])) return
    check = expr(check.statements[0].expression)
  }
  if (!binary(check, K.AmpersandAmpersandToken)) return
  const a = order(check.left), b = order(check.right)
  if (!a || !b) return
  const aliases = []
  let table = resolve(ctx, m.expression, aliases)
  const values = table && ts.isCallExpression(table)
  if (values) {
    const f = table.expression
    if (!ts.isPropertyAccessExpression(f) || f.name.text !== "values" ||
        !ts.isIdentifier(f.expression) || f.expression.text !== "Object" || table.arguments.length !== 1) return
    const object = ctx.declaration(f.expression)
    if (!object || !ctx.program.isSourceFileDefaultLibrary(object.getSourceFile())) return
    table = resolve(ctx, table.arguments[0], aliases)
  }
  const param = table && ts.isIdentifier(table) && ctx.declaration(table)
  if (!param || !ts.isParameter(param) || param.dotDotDotToken || !sync(param.parent)) return
  const consumer = param.parent
  if (ts.findAncestor(call, ts.isFunctionLike) !== consumer) return
  for (const [[l, x, lowerInclusive], [y, r, upperInclusive]] of [[a, b], [b, a]]) {
    if (!ts.isIdentifier(x) || !sameRead(ctx, x, y) || ts.findAncestor(ctx.declaration(x), n => n === predicate)) continue
    const lower = field(ctx, l, predicate.parameters[0]), upper = field(ctx, r, predicate.parameters[0])
    if (!lower?.length || !upper?.length || JSON.stringify(lower) === JSON.stringify(upper)) continue
    if (![l, x, r].every((n) => numeric(ctx, n))) continue
    return {
      consumer, index: consumer.parameters.indexOf(param), tables: [param, ...aliases],
      values, check, lower, upper, lowerInclusive, upperInclusive,
    }
  }
}

function lookup(row, path) {
  for (const key of path) {
    if (!row || !ts.isObjectLiteralExpression(row)) return
    if (row.properties.some((p) => ts.isSpreadAssignment(p) || ts.isComputedPropertyName(p.name))) return
    const matches = row.properties.filter((p) => p.name.text === key)
    if (matches.length !== 1) return
    const p = matches[0]
    row = ts.isPropertyAssignment(p) ? expr(p.initializer) : ts.isShorthandPropertyAssignment(p) ? p.name : undefined
  }
  return row
}

function iteration(loop) {
  if (ts.isForOfStatement(loop) || ts.isForStatement(loop)) return loop.statement
  if (!ts.isExpressionStatement(loop) || !ts.isCallExpression(loop.expression)) return
  const { expression: m, arguments: args } = loop.expression
  if (ts.isPropertyAccessExpression(m) && m.name.text === "forEach" && sync(args[0])) return args[0].body
}

// Rewriting one fixed key cannot describe adjacent rows. Require the
// subscript to depend on the iteration, including through a property read.
function loopIndex(ctx, loop, index) {
  const pending = [index], seen = new Set()
  while (pending.length) {
    const n = resolve(ctx, pending.pop())
    if (!n || seen.has(n)) continue
    seen.add(n)
    if (ts.isIdentifier(n)) {
      const d = ctx.declaration(n)
      if (d && ts.findAncestor(d, (parent) => parent === loop)) return true
    }
    if (member(n)) pending.push(n.expression)
    if (ts.isElementAccessExpression(n)) pending.push(n.argumentExpression)
  }
  return false
}

function delta(ctx, high, rhs, offsets) {
  if (sameRead(ctx, high, rhs)) return 0
  if (!(binary(rhs, K.PlusToken) || binary(rhs, K.MinusToken)) || !sameRead(ctx, high, rhs.left)) return
  let n = resolve(ctx, rhs.right, offsets), sign = binary(rhs, K.MinusToken) ? -1 : 1
  if (!n || !numeric(ctx, n) || !numeric(ctx, rhs)) return
  if (ts.isPrefixUnaryExpression(n) && n.operator === K.MinusToken) {
    n = expr(n.operand)
    sign *= -1
  }
  if (!ts.isNumericLiteral(n)) return null
  const step = sign * Number(n.text)
  return Number.isFinite(step) ? step || 0 : null
}

// The loop emits one row and then advances a cursor declared outside it.
// Compare the entire upper read, including the declaration of each index.
function* writers(ctx, owner, range, writes) {
  if (!ts.isBlock(owner.body)) return
  const statements = owner.body.statements, ret = statements.at(-1)
  if (!ret || !ts.isReturnStatement(ret)) return
  const table = expr(ret.expression)
  const d = table && ts.isIdentifier(table) && ctx.declaration(table)
  if (!isConst(d) || !d.initializer || d.parent.parent.parent !== owner.body) return
  const init = expr(d.initializer), array = ts.isArrayLiteralExpression(init)
  if (!array && !(range.values && ts.isObjectLiteralExpression(init))) return
  for (const loop of statements) {
    const body = iteration(loop)
    if (!body || !ts.isBlock(body) || body.statements.length < 2 || d.pos >= loop.pos) continue
    const [write, update] = body.statements.slice(-2)
    if (!ts.isExpressionStatement(write) || !ts.isExpressionStatement(update)) continue
    const emit = expr(write.expression), site = expr(update.expression)
    if (!binary(site, K.EqualsToken) || !ts.isIdentifier(site.left)) continue
    let row
    if (binary(emit, K.EqualsToken) && ts.isElementAccessExpression(emit.left) &&
        sameRead(ctx, table, emit.left.expression) && loopIndex(ctx, loop, emit.left.argumentExpression)) {
      row = expr(emit.right)
    } else if (array && ts.isCallExpression(emit) && emit.arguments.length === 1 &&
        ts.isPropertyAccessExpression(emit.expression) && emit.expression.name.text === "push" &&
        sameRead(ctx, table, emit.expression.expression)) row = expr(emit.arguments[0])
    const low = lookup(row, range.lower), high = lookup(row, range.upper)
    if (!low || !high || ts.isLiteralExpression(high) || !sameRead(ctx, low, site.left) ||
        !numeric(ctx, high) || !numeric(ctx, low)) continue
    const cursor = ctx.declaration(site.left)
    if (!cursor || !ts.isVariableDeclaration(cursor) || isConst(cursor) ||
        cursor.parent.parent.parent !== owner.body || cursor.pos >= loop.pos) continue
    if (writes.get(cursor)?.some((n) => n !== site)) continue
    // A trailing entry may close the final range. A reset of the table or
    // another mutation in the iteration invalidates the inferred link.
    if (writes.get(d)?.some((n) => n !== emit && !(n.pos >= loop.end &&
        binary(n, K.EqualsToken) && ts.isElementAccessExpression(n.left) &&
        sameRead(ctx, n.left.expression, table)))) continue
    const offsets = []
    const step = delta(ctx, high, expr(site.right), offsets)
    if (step !== undefined) yield { emit, site, step, offsets }
  }
}

// Test only the two inner comparisons. Outer endpoints, actual inputs and
// runtime reachability are unknown. Reject a rounded-away interior sample.
function boundary(step, lowerInclusive, upperInclusive) {
  if (step === null) return { kind: "unknown", witness: null, integerWitness: null }
  if (step === 0 && lowerInclusive !== upperInclusive)
    return { kind: "contiguous", witness: null, integerWitness: null }
  const gap = step > 0 || (step === 0 && !lowerInclusive)
  function probe(upper, input) {
    const nextLower = upper + step
    if (!Number.isFinite(nextLower) || (step !== 0 && nextLower === upper)) return null
    const left = upperInclusive ? input <= upper : input < upper
    const right = lowerInclusive ? input >= nextLower : input > nextLower
    return left === !gap && right === !gap ? { upper, nextLower, input } : null
  }
  const half = Math.sign(step) * Math.min(0.5, Math.abs(step) / 2) || 0
  const witness = probe(1, 1 + half) || probe(0, half) || probe(0, step)
  const integerWitness = Number.isInteger(1 - half) ? null : probe(1 - half, 1)
  return { kind: gap ? "gap" : "overlap", witness, integerWitness }
}

function scan(ctx) {
  const at = (n) => ({ file: ctx.file(n), line: line(n), end: line(n, true), start: n.getStart() })
  const id = (n) => ctx.file(n) + "@" + n.getStart()
  const production = (node) => !testFile.test(ctx.file(node))
  const files = ctx.program.getSourceFiles().filter((f) => ctx.local(f) && !f.parseDiagnostics.length && production(f))
  const readers = new Map(), facts = new Map(), writes = new Map()
  for (const file of files) {
    const possible = file.text.includes("&&")
    walk(file, (n) => {
      trackWrite(ctx, writes, n)
      if (!possible || !ts.isCallExpression(n)) return
      const range = reader(ctx, n)
      if (!range) return
      if (!readers.has(range.consumer)) readers.set(range.consumer, [])
      readers.get(range.consumer).push(range)
    })
  }
  if (!readers.size) return []
  for (const file of files) {
    walk(file, (call) => {
      if (!ts.isCallExpression(call) || !call.arguments.length) return
      for (const range of readers.get(target(ctx, call)) || []) {
        const aliases = [], input = resolve(ctx, call.arguments[range.index], aliases)
        const owner = target(ctx, input)
        if (!owner || !production(owner) || [...aliases, ...range.tables].some((d) => writes.has(d) || !production(d))) continue
        const { consumer, check, lower, upper, lowerInclusive, upperInclusive } = range
        const route = [input, ...aliases.reverse(), call]
        for (const { emit, site, step, offsets } of writers(ctx, owner, range, writes)) {
          // Changes elsewhere in the enclosing function or file do not
          // make an unchanged contract part of this revision's evidence.
          if (!offsets.every(production) || ![emit, site, check, ...route, ...offsets].some(ctx.hit)) continue
          const key = JSON.stringify([id(site), id(check)])
          const via = route.map(at)
          if (facts.has(key)) facts.get(key).alternatives.push(via)
          else facts.set(key, {
            id: facts.size, owner: id(owner), consumer: id(consumer), site: at(site), emit: at(emit), check: at(check),
            lower, upper, step, lowerInclusive, upperInclusive, via, alternatives: [],
            ...(offsets.length && { offsets: offsets.map(at) }),
            ...boundary(step, lowerInclusive, upperInclusive),
          })
        }
      }
    })
  }
  return [...facts.values()]
}

module.exports = { scan }
