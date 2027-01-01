"use strict"

const ts = require("typescript")
const { expr } = require("./context.cjs")
const K = ts.SyntaxKind
const comparisons = new Map([
  [K.EqualsEqualsEqualsToken, (a, b) => a === b],
  [K.ExclamationEqualsEqualsToken, (a, b) => a !== b],
  [K.LessThanToken, (a, b) => a < b],
  [K.LessThanEqualsToken, (a, b) => a <= b],
  [K.GreaterThanToken, (a, b) => a > b],
  [K.GreaterThanEqualsToken, (a, b) => a >= b],
])

// Use the actual declaration of each built-in, including the method. A
// shadowed name or a declaration merged with a project type is inconclusive.
function standard(ctx, node) {
  const ds = ctx.checker.getSymbolAtLocation(node)?.declarations
  return !!ds?.length && ds.every((d) => ctx.program.isSourceFileDefaultLibrary(d.getSourceFile()))
}

class Unsupported extends Error {}

// Only the operations below act on our own primitive values. No snapshot code,
// property lookup on a sampled object or user-supplied function is executed.
function analyze(ctx, fn) {
  const bounds = new Set(), input = fn.parameters[0]
  let numeric = false
  const same = (n) => ts.isIdentifier(expr(n)) && ctx.declaration(expr(n)) === input
  function operand(node) {
    const n = expr(node)
    if (same(n)) return (x) => x
    if (ts.isTypeOfExpression(n) && same(n.expression)) return (x) => typeof x
    if (n.kind === K.NullKeyword) return () => null
    if (ts.isStringLiteralLike(n)) return () => n.text
    const negative = ts.isPrefixUnaryExpression(n) && n.operator === K.MinusToken
    const literal = negative ? expr(n.operand) : n
    if (ts.isNumericLiteral(literal)) {
      const value = Number(literal.text) * (negative ? -1 : 1)
      if (Number.isFinite(value)) {
        numeric = true
        bounds.add(value)
        return () => value
      }
    }
    throw new Unsupported("比較対象を特定できません。")
  }
  function predicate(node) {
    const n = expr(node)
    if (n.kind === K.TrueKeyword || n.kind === K.FalseKeyword) return () => n.kind === K.TrueKeyword
    if (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken) {
      const inner = predicate(n.operand)
      return (x) => !inner(x)
    }
    if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression)) {
      const { expression: receiver, name } = n.expression
      if (ts.isIdentifier(receiver) && receiver.text === "Number" && !ts.isOptionalChain(n) &&
          n.arguments.length === 1 && same(n.arguments[0]) && standard(ctx, receiver) && standard(ctx, name)) {
        numeric = true
        if (name.text === "isInteger") return Number.isInteger
        if (name.text === "isFinite") return Number.isFinite
      }
      throw new Unsupported("標準の Number による入力検査と確認できません。")
    }
    if (ts.isBinaryExpression(n)) {
      const op = n.operatorToken.kind
      if (op === K.AmpersandAmpersandToken || op === K.BarBarToken) {
        const left = predicate(n.left), right = predicate(n.right)
        return op === K.AmpersandAmpersandToken ? (x) => left(x) && right(x) : (x) => left(x) || right(x)
      }
      const test = comparisons.get(op)
      if (test) {
        const left = operand(n.left), right = operand(n.right)
        for (const [a, b] of [[expr(n.left), expr(n.right)], [expr(n.right), expr(n.left)]])
          if (ts.isTypeOfExpression(a) && ts.isStringLiteralLike(b) && b.text === "number") numeric = true
        return (x) => test(left(x), right(x))
      }
    }
    throw new Unsupported("未対応の真偽式があります。")
  }
  function statement(n, next) {
    if (ts.isBlock(n)) return n.statements.reduceRight((tail, s) => statement(s, tail), next)
    if (ts.isReturnStatement(n) && n.expression) return predicate(n.expression)
    if (ts.isIfStatement(n)) {
      const test = predicate(n.expression)
      const yes = statement(n.thenStatement, next)
      const no = n.elseStatement ? statement(n.elseStatement, next) : next
      if (!yes || !no) throw new Unsupported("戻り値がない分岐があります。")
      return (x) => (test(x) ? yes : no)(x)
    }
    throw new Unsupported("未対応の文があります。")
  }

  try {
    const decide = ts.isBlock(fn.body) ? statement(fn.body, null) : predicate(fn.body)
    if (!decide) throw new Unsupported("戻り値を確認できません。")
    return { decide, numeric, bounds: [...bounds], notes: [] }
  } catch (error) {
    if (!(error instanceof Unsupported)) throw error
    return { numeric: false, bounds: [], notes: [error.message] }
  }
}

module.exports = { analyze, standard }
