"use strict"

const ts = require("typescript")
const { expr, clean } = require("./context.cjs")
const { readDecisions, member, property, isConst, constant, pathBinding } = require("./decisions.cjs")
const K = ts.SyntaxKind
const arithmetic = new Set([K.PlusToken, K.MinusToken, K.SlashToken, K.AsteriskToken])
const display = (n) => n ? clean(n).slice(0, 160) : null

function describe(d) {
  return {
    kind: d.kind,
    site: d.site,
    test: display(d.test),
    touched: d.touched,
    traceable: d.traceable,
    values: Object.fromEntries(d.arms.map((a) => [a.value, display(a.result)])),
    default: display(d.fallback),
    id: d.id,
    root: d.root,
    origins: d.origins,
  }
}

// A spread, computed key or repeated field could replace the selected value.
function project(node, fields) {
  let value = expr(node)
  for (const field of fields) {
    if (!value || !ts.isObjectLiteralExpression(value)) return
    let found
    for (const prop of value.properties) {
      const name = constant(prop.name)
      if (name == null) return
      if (name !== field) continue
      if (found) return
      if (ts.isShorthandPropertyAssignment(prop)) found = prop.name
      else if (ts.isPropertyAssignment(prop)) found = prop.initializer
      else return
    }
    value = expr(found)
  }
  return value
}

function scan(ctx) {
  const { byHead, at, declaration, callee, blank, key, mutated, sources, remember } = readDecisions(ctx)
  const routes = []
  // Never publish a partial graph when expansion exhausts the traversal budget.
  let remaining = 150000
  function spend(count, depth, calls) {
    remaining -= count
    if (remaining < 0 || depth > 40 || calls > 8) throw Error("Decision route traversal limit exceeded")
  }

  // Work backwards from a branch's returned value. Calls in discarded statements
  // do not participate. Match criteria belong to the graph query.
  function trace(outer, label, node, fields, frame, steps, stack) {
    const n = expr(node)
    if (!n) return
    spend(1, steps.length, stack.length)
    function step(node, kind, detail = display(node)) {
      return [...steps, { kind, at: at(node), detail }]
    }
    function record(inner, env, history) {
      if (!inner.traceable || inner === outer) return
      spend(inner.arms.length, history.length, stack.length)
      const input = key(inner.test, env)
      const output = (value) => display(project(value, fields))
      routes.push({
        start: outer.id,
        label,
        steps: history,
        end: inner.id,
        ...(input && { binding: remember(input) }),
        fields,
        outputs: inner.arms.map((a) => output(a.result)),
        fallback: output(inner.fallback),
      })
    }

    if (byHead.has(n)) return record(byHead.get(n), frame, steps)
    if (ts.isIdentifier(n)) {
      const binding = pathBinding(declaration(n))
      if (!binding || mutated.has(binding.d)) return
      const { d, parts } = binding
      const path = parts.concat(fields)
      const actual = frame.get(d)
      if (actual) trace(outer, label, actual.node, path, actual.frame, step(d, "parameter"), stack)
      else if (isConst(d)) trace(outer, label, d.initializer, path, frame, step(d, "binding", display(d.name)), stack)
      return
    }
    if (member(n)) {
      const name = property(n)
      if (name != null) trace(outer, label, n.expression, [name, ...fields], frame, step(n, "property"), stack)
      return
    }
    if (ts.isObjectLiteralExpression(n)) {
      const value = project(n, fields)
      if (value && value !== n) trace(outer, label, value, [], frame, step(n, "returned field", fields.join(".")), stack)
      return
    }
    if (ts.isBinaryExpression(n) && !fields.length && arithmetic.has(n.operatorToken.kind)) {
      for (const child of [n.left, n.right]) trace(outer, label, child, [], frame, step(n, "operation"), stack)
      return
    }
    if (!ts.isCallExpression(n)) return
    const fn = callee(n)
    if (!fn?.body || stack.includes(fn) || fn.asteriskToken || fn.modifiers?.some((m) => m.kind === K.AsyncKeyword)) return
    const env = new Map(frame)
    for (const [i, formal] of fn.parameters.entries()) {
      if (formal.dotDotDotToken || formal.initializer) return
      if (n.arguments[i]) env.set(formal, { node: n.arguments[i], frame })
    }
    const name = ts.isIdentifier(n.expression) ? display(n.expression) : "λ"
    const history = step(n, "call", name + "(" + n.arguments.map(display).join(", ") + ")")
    // A change anywhere inside the function is not itself a changed transfer.
    history.push({
      kind: "callee",
      at: { ...at(fn), changed: false },
      detail: fn.parameters.map((p) => display(p.name)).join(", "),
    })
    spend(1, history.length, stack.length + 1)
    let body = expr(fn.body)
    if (ts.isBlock(body)) {
      const terminal = body.statements.find((s) =>
        ts.isReturnStatement(s) || ts.isIfStatement(s) || ts.isSwitchStatement(s) || ts.isTryStatement(s),
      )
      if (!terminal) return
      if (byHead.has(terminal)) return record(byHead.get(terminal), env, history)
      if (!ts.isReturnStatement(terminal)) return
      body = terminal.expression
    }
    trace(outer, label, body, fields, env, history, stack.concat(fn))
  }

  for (const outer of byHead.values()) {
    if (!outer.traceable) continue
    for (const arm of outer.arms) {
      if (arm.result) trace(outer, arm.value, arm.result, [], blank, [], [])
    }
  }
  return { points: Array.from(byHead.values(), describe), routes, sources: Object.fromEntries(sources) }
}

module.exports = { scan }
