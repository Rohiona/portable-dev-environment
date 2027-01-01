"use strict"

const ts = require("typescript")
const { expr, line, raw } = require("./context.cjs")
const { isConst, member, property } = require("./decisions.cjs")
const K = ts.SyntaxKind

// Index each relevant scope once, even for fixtures shared across assertions.
const uses = new WeakMap()
function references(ctx, scope) {
  if (uses.has(scope)) return uses.get(scope)
  const byDeclaration = new Map()
  let budget = 50000
  function visit(n) {
    if (--budget < 0) return true
    if (ts.isIdentifier(n)) {
      const d = ctx.declaration(n)
      if (d && (isConst(d) || ts.isParameter(d)) && d.name !== n) {
        if (!byDeclaration.has(d)) byDeclaration.set(d, [])
        byDeclaration.get(d).push(n)
      }
    }
    return ts.forEachChild(n, visit)
  }
  uses.set(scope, visit(scope) ? null : byDeclaration)
  return uses.get(scope)
}

function outer(n) {
  while (ts.isOuterExpression(n.parent)) n = n.parent
  return n
}

// Track all aliases. If another call shares this fixture, also check uses
// of the corresponding parameter, including branches skipped by this call.
function stable(ctx, root, fn, call, fields) {
  const aliases = new Set([root])
  let budget = 2048
  for (const d of aliases) {
    if (aliases.size > 32 || !ts.isIdentifier(d.name) || ts.getCombinedModifierFlags(d) & ts.ModifierFlags.Export)
      return false
    const refs = references(ctx, d.getSourceFile() === root.getSourceFile() ? root.getSourceFile() : fn)
    if (!refs) return false
    for (const n of refs.get(d) || []) {
      if (--budget < 0) return false
      const use = outer(n), p = use.parent
      if (isConst(p) && p.initializer === use) aliases.add(p)
      else if (member(p) && p.expression === use) {
        const read = outer(p), parent = read.parent
        if (ts.isAssignmentTarget(read) || ts.isDeleteExpression(parent)) return false
        if (ts.isCallExpression(parent) && parent.expression === read) {
          const method = expr(fields.get(property(p)))
          if (!method || !ts.isArrowFunction(method)) return false
        }
      } else if (ts.isCallExpression(p) && ctx.checker.getResolvedSignature(p)?.declaration === fn) {
        if (p === call) continue
        const param = fn.parameters[p.arguments.indexOf(use)]
        if (!param || p.arguments.some(ts.isSpreadElement)) return false
        aliases.add(param)
      } else if (!(ts.isPrefixUnaryExpression(p) && p.operator === K.ExclamationToken ||
                   ts.isIfStatement(p) && p.expression === use ||
                   ts.isBinaryExpression(p) && [K.EqualsEqualsEqualsToken, K.ExclamationEqualsEqualsToken].includes(p.operatorToken.kind)))
        return false
    }
  }
  return true
}

function fixture(ctx, arg, fn, call) {
  let n = expr(arg), root
  for (let i = 0; n && ts.isIdentifier(n); i++) {
    root = ctx.declaration(n)
    if (i >= 8 || !isConst(root) || root.getSourceFile() !== arg.getSourceFile() || root.end > n.pos) return
    n = expr(root.initializer)
  }
  if (!n || !ts.isObjectLiteralExpression(n)) return n
  if (n.properties.length > 256) return
  const fields = new Map()
  for (const p of n.properties) {
    if ((!ts.isPropertyAssignment(p) && !ts.isMethodDeclaration(p)) ||
        ts.isComputedPropertyName(p.name) || p.name.text === "__proto__" || fields.has(p.name.text)) return
    fields.set(p.name.text, p.initializer)
  }
  if (!root || stable(ctx, root, fn, call, fields)) return fields
}

// Follow only the executed prefix of a sequence of guards. No fixture code
// (including unrelated methods) is executed to determine a value.
function trace(ctx, fn, call, expected) {
  expected = expr(expected)
  if (!expected || !ts.isStringLiteralLike(expected) || !fn?.body || fn.asteriskToken ||
      fn.getSourceFile().parseDiagnostics.length || call.getSourceFile().parseDiagnostics.length ||
      fn.modifiers?.some((m) => m.kind === K.AsyncKeyword || ts.isDecorator(m)) ||
      fn.parameters.some((p) => !ts.isIdentifier(p.name) || p.initializer || p.dotDotDotToken || p.name.text === "this") ||
      ts.isOptionalChain(call) || call.arguments.some(ts.isSpreadElement) ||
      ctx.checker.getResolvedSignature(call)?.declaration !== fn) return null

  const site = (n) => ({ file: ctx.file(n), start: n.getStart(), line: line(n), end: line(n, true) })
  const inputs = new Map(), conditions = []
  const indexOf = (n) => ts.isIdentifier(n) ? fn.parameters.indexOf(ctx.declaration(n)) : -1
  function input(index) {
    if (!inputs.has(index)) inputs.set(index, fixture(ctx, call.arguments[index], fn, call))
    return inputs.get(index)
  }
  const unknown = Symbol()
  let budget = 128
  function value(node) {
    let n = expr(node)
    if (--budget < 0) return unknown
    if (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken) {
      const v = value(n.operand)
      return v === unknown ? unknown : !v
    }
    if (ts.isBinaryExpression(n)) {
      const op = n.operatorToken.kind
      if (op !== K.EqualsEqualsEqualsToken && op !== K.ExclamationEqualsEqualsToken) return unknown
      const a = value(n.left), b = value(n.right)
      if (a === unknown || b === unknown || a instanceof Map && b instanceof Map) return unknown
      return op === K.EqualsEqualsEqualsToken ? a === b : a !== b
    }
    if (member(n)) {
      const obj = input(indexOf(expr(n.expression)))
      n = obj instanceof Map && expr(obj.get(property(n)))
    } else if (ts.isIdentifier(n)) {
      if (n.text === "undefined" && !ctx.declaration(n)) return undefined
      n = input(indexOf(n))
    }
    if (!n) return unknown
    if (n instanceof Map) return n
    if (ts.isStringLiteralLike(n)) return n.text
    if (ts.isNumericLiteral(n)) return Number(n.text)
    if (n.kind === K.NullKeyword) return null
    if (n.kind === K.TrueKeyword || n.kind === K.FalseKeyword) return n.kind === K.TrueKeyword
    return unknown
  }

  const pending = [fn.body]
  while (pending.length && --budget > 0) {
    const s = pending.pop()
    if (ts.isBlock(s)) {
      if (s.statements.length > budget) return null
      pending.push(...Array.from(s.statements).reverse())
    } else if (ts.isIfStatement(s)) {
      const test = value(s.expression)
      if (test === unknown) return null
      conditions.push({ site: site(s.expression), text: raw(s.expression) + " → " + !!test })
      const next = test ? s.thenStatement : s.elseStatement
      if (next) pending.push(next)
    } else {
      const result = expr(ts.isReturnStatement(s) ? s.expression : s === fn.body && s)
      if (!member(result) || ts.isOptionalChain(result)) return null
      const index = indexOf(expr(result.expression)), field = property(result)
      const obj = input(index), source = obj instanceof Map && obj.get(field)
      const literal = expr(source)
      if (!literal || !ts.isStringLiteralLike(literal) || literal.text !== expected.text) return null
      return { index, field, parameter: fn.parameters[index].name.text, source: site(source),
        returned: site(s), value: literal.text, conditions }
    }
  }
  return null
}

module.exports = { trace }
