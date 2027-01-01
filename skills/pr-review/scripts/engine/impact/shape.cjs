"use strict"
// Pure predicate syntax. Bindings local to an expression's function may be renamed.
// Keep order, optional access, operators, property keys and literal values intact.
const ts = require("typescript")
const K = ts.SyntaxKind
const ops = new Set(["===", "!==", "==", "!=", "<", ">", "<=", ">="])
function signature(e, slot) {
  const names = new Map()
  let comparisons = 0
  const unsupported = new Error("unsupported")
  function node(n) {
    if (ts.isParenthesizedExpression(n)) return node(n.expression)
    if (ts.isBinaryExpression(n)) {
      let op = n.operatorToken.getText()
      if (ops.has(op)) comparisons++
      else if (op !== "&&" && op !== "||") throw unsupported
      return [op, node(n.left), node(n.right)]
    }
    if (ts.isTypeOfExpression(n)) return ["typeof", node(n.expression)]
    if (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken) return ["!", node(n.operand)]
    if (ts.isPropertyAccessExpression(n))
      return [n.questionDotToken ? "?." : ".", node(n.expression), n.name.text]
    if (ts.isIdentifier(n)) {
      const key = slot(n)
      if (key == null) return ["global", n.text]
      if (ts.isParameter(key)) {
        const i = key.parent.parameters.indexOf(key)
        return ["parameter", i]
      }
      if (ts.isBindingElement(key) && ts.isObjectBindingPattern(key.parent))
        return ["binding-field", (key.propertyName || key.name).getText()]
      if (!names.has(key)) names.set(key, names.size)
      return ["binding", names.get(key)]
    }
    if (ts.isStringLiteralLike(n) || ts.isNumericLiteral(n)) return [n.kind, n.text]
    if ([K.TrueKeyword, K.FalseKeyword, K.NullKeyword].includes(n.kind)) return [n.kind]
    throw unsupported
  }
  try {
    const parts = node(e)
    return comparisons > 0 ? { key: JSON.stringify(parts), comparisons } : null
  } catch (err) {
    if (err !== unsupported) throw err
    return null
  }
}
module.exports = { signature }
