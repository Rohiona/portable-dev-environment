"use strict"

const ts = require("typescript")
const { expr, clean } = require("./context.cjs")
const { isConst, member, property } = require("./decisions.cjs")

// A dependency of the inspected expression, never a proof the matcher
// would distinguish a defect. Stop on mutation, multiple roots or ambiguity.
function observation(ctx, operand, calls, site) {
  const steps = new Map()
  let remaining = 40
  function follow(value) {
    const n = expr(value)
    if (!n || --remaining < 0) return
    if (calls.has(n)) return calls.get(n)
    if (ts.isOptionalChain(n)) return
    if (ts.isIdentifier(n)) {
      const d = ctx.declaration(n)
      if (!isConst(d) || !ts.isIdentifier(d.name) || d.end >= n.getStart() ||
          d.getSourceFile() !== n.getSourceFile()) return
      steps.set(d, "binding")
      return follow(d.initializer)
    }
    if (member(n) && property(n) != null) {
      steps.set(n, "property")
      return follow(n.expression)
    }
    if (ts.isNewExpression(n) && n.arguments?.length === 1 && !ts.isSpreadElement(n.arguments[0])) {
      steps.set(n, "constructor")
      return follow(n.arguments[0])
    }
    if (ts.isCallExpression(n) && member(n.expression) && n.arguments.every(ts.isStringLiteralLike)) {
      steps.set(n, "method")
      return follow(n.expression)
    }
    if (ts.isTemplateExpression(n)) {
      steps.set(n, "template")
      const items = n.templateSpans.map(s => follow(s.expression))
      if (items.every(c => c && c === items[0])) return items[0]
    }
  }
  const call = follow(operand)
  if (!call || call.kind !== "call" || !steps.size) return
  return { call, expression: clean(operand).slice(0, 180),
    via: [...steps].map(([n, kind]) => ({...site(n), kind})) }
}
module.exports = { observation }
