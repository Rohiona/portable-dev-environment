"use strict"

const ts = require("typescript")
const { expr, walk, line, clean } = require("./context.cjs")
const K = ts.SyntaxKind
const isFunction = (n) => n && (ts.isArrowFunction(n) || ts.isFunctionExpression(n) || ts.isFunctionDeclaration(n))
const member = (n) => n && (ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n))
const isConst = (d) => d && ts.isVariableDeclaration(d) && !!(d.parent.flags & ts.NodeFlags.Const)
const constant = (n) =>
  n && (ts.isIdentifier(n) || ts.isStringLiteralLike(n) || ts.isNumericLiteral(n)) ? n.text : null

function property(n) {
  if (ts.isPropertyAccessExpression(n)) return n.name.text
  const index = expr(n.argumentExpression)
  return index && (ts.isStringLiteralLike(index) || ts.isNumericLiteral(index)) ? index.text : null
}

// Preserve the distinction between literal strings and other kinds of literals.
function literal(node) {
  const n = expr(node)
  if (ts.isStringLiteralLike(n)) return JSON.stringify(n.text)
  if (ts.isNumericLiteral(n)) return String(Number(n.text))
  if (ts.isPrefixUnaryExpression(n) && n.operator === K.MinusToken && ts.isNumericLiteral(n.operand))
    return String(-Number(n.operand.text))
  if ([K.TrueKeyword, K.FalseKeyword, K.NullKeyword].includes(n.kind)) return n.getText()
}

function alternatives(condition) {
  const pending = [condition], tests = []
  while (pending.length) {
    const n = expr(pending.pop())
    if (!ts.isBinaryExpression(n)) return
    if (n.operatorToken.kind === K.BarBarToken) {
      pending.push(n.right, n.left)
      continue
    }
    if (n.operatorToken.kind !== K.EqualsEqualsEqualsToken) return
    const left = literal(n.left), right = literal(n.right)
    if ((left == null) === (right == null)) return
    tests.push({ test: expr(left == null ? n.left : n.right), value: left ?? right })
  }
  return tests
}

function returned(n) {
  if (n && ts.isBlock(n) && n.statements.length === 1) n = n.statements[0]
  return n && ts.isReturnStatement(n) ? expr(n.expression) : undefined
}

function readSwitch(n) {
  const arms = [], pending = []
  let fallback
  for (const clause of n.caseBlock.clauses) {
    if (ts.isCaseClause(clause)) {
      const value = literal(clause.expression)
      if (value == null) return
      pending.push(value)
    }
    if (!clause.statements.length) continue // Labels with a shared body.
    const result = clause.statements.length === 1 ? returned(clause.statements[0]) : undefined
    if (ts.isDefaultClause(clause)) fallback = result
    for (const value of pending) arms.push({ test: expr(n.expression), value, result })
    pending.length = 0
  }
  return { kind: "switch", arms, fallback }
}

// Follow fixed object bindings (including renames) back to their declaration.
function pathBinding(d) {
  const parts = []
  while (d && ts.isBindingElement(d)) {
    if (!ts.isObjectBindingPattern(d.parent) || d.initializer || d.dotDotDotToken) return
    const name = constant(d.propertyName || d.name)
    if (name == null) return
    parts.unshift(name)
    d = d.parent.parent
  }
  if (d) return { d, parts }
}

function readDecisions(ctx) {
  const at = (n) => ({ file: ctx.file(n), line: line(n), end: line(n, true), changed: ctx.hit(n) })
  const sources = new Map(), calls = new Map(), mutated = new Set(), heads = [], writes = []
  const blank = new Map()
  function declaration(n) {
    const d = ctx.declaration(n)
    if (ctx.local(d) && !d.getSourceFile().parseDiagnostics.length) return d
  }
  function callee(call) {
    if (call.questionDotToken || call.arguments.some(ts.isSpreadElement)) return
    const seen = new Set()
    let value = expr(call.expression)
    while (value && !seen.has(value)) {
      if (isFunction(value)) return value
      if (!ts.isIdentifier(value)) return
      const d = declaration(value)
      if (isFunction(d)) return d
      if (!isConst(d)) return
      if (seen.size >= 8) throw Error("Decision callee alias limit exceeded")
      seen.add(value)
      value = expr(d.initializer)
    }
  }
  for (const file of ctx.program.getSourceFiles()) {
    if (!ctx.local(file) || file.parseDiagnostics.length) continue
    walk(file, (n) => {
      if (ts.isIfStatement(n) || ts.isSwitchStatement(n) || ts.isConditionalExpression(n)) heads.push(n)
      if (ts.isCallExpression(n) && ts.isIdentifier(expr(n.expression))) {
        const fn = callee(n)
        if (fn) {
          if (!calls.has(fn)) calls.set(fn, [])
          calls.get(fn).push(n)
        }
      }
      if (
        ts.isBinaryExpression(n) &&
        n.operatorToken.kind >= K.FirstAssignment &&
        n.operatorToken.kind <= K.LastAssignment
      ) writes.push(n.left)
      if (
        (ts.isPostfixUnaryExpression(n) || ts.isPrefixUnaryExpression(n)) &&
        [K.PlusPlusToken, K.MinusMinusToken].includes(n.operator)
      ) writes.push(n.operand)
      if (ts.isDeleteExpression(n)) writes.push(n.expression)
    })
  }
  // A visible write to any property of an alias invalidates the input identity.
  for (let n of writes) {
    while (n) {
      n = expr(n)
      if (member(n)) {
        n = n.expression
        continue
      }
      if (!ts.isIdentifier(n)) break
      const binding = pathBinding(declaration(n))
      if (!binding || mutated.has(binding.d)) break
      mutated.add(binding.d)
      n = isConst(binding.d) && binding.d.initializer
    }
  }

  // Identities are local to the current program. Resolve a parameter in the frame
  // of its actual argument, keeping the complete property path in the identity.
  function key(node, frame = blank, fields = [], depth = 0) {
    const n = expr(node)
    if (!n) return
    if (depth > 28) throw Error("Decision input depth limit exceeded")
    if (member(n)) {
      const name = property(n)
      if (name != null) return key(n.expression, frame, [name, ...fields], depth + 1)
      return
    }
    if (!ts.isIdentifier(n)) return
    const binding = pathBinding(declaration(n))
    if (!binding || mutated.has(binding.d)) return
    const { d, parts } = binding
    fields = parts.concat(fields)
    if (frame.has(d)) {
      const actual = frame.get(d)
      return key(actual.node, actual.frame, fields, depth + 1)
    }
    if (isConst(d)) {
      const init = expr(d.initializer)
      if (!init) return
      if (member(init) || ts.isIdentifier(init)) return key(init, frame, fields, depth + 1)
    } else if (!ts.isParameter(d) || d.dotDotDotToken || d.initializer) return
    const identity = JSON.stringify([ctx.file(d) + "@" + d.getStart(), ...fields])
    return { d, fields, identity }
  }
  function remember({ d, fields, identity }) {
    if (!sources.has(identity)) sources.set(identity, { site: at(d), base: clean(d.name).slice(0, 80), fields })
    return identity
  }
  let remaining = 150000
  function origins(input, seen = new Set(), depth = 0) {
    if (!input || seen.has(input.identity)) return seen
    if (depth > 6) throw Error("Decision caller depth limit exceeded")
    seen.add(remember(input))
    if (ts.isParameter(input.d)) {
      const fn = input.d.parent, index = fn.parameters.indexOf(input.d)
      for (const call of calls.get(fn) || []) {
        if (--remaining < 0) throw Error("Decision caller traversal limit exceeded")
        origins(key(call.arguments[index], blank, input.fields), seen, depth + 1)
      }
    }
    return seen
  }

  const consumed = new Set(), byHead = new Map()
  function readChain(n) {
    const ternary = ts.isConditionalExpression(n), arms = []
    let fallback
    while (n && !consumed.has(n)) {
      const tests = alternatives(ternary ? n.condition : n.expression)
      if (!tests) break
      if (arms.length) {
        const first = key(arms[0].test)
        if (!first || first.identity !== key(tests[0].test)?.identity) break
      }
      const result = ternary ? expr(n.whenTrue) : returned(n.thenStatement)
      for (const test of tests) arms.push({ ...test, result })
      consumed.add(n)
      let next = ternary ? expr(n.whenFalse) : n.elseStatement
      if (!ternary && !next && result && n.parent.statements) {
        const list = n.parent.statements
        next = list[list.indexOf(n) + 1] // Sequential early returns.
      }
      if (!next || !(ternary ? ts.isConditionalExpression(next) : ts.isIfStatement(next))) {
        fallback = ternary ? next : returned(next)
        break
      }
      n = next
    }
    return { kind: ternary ? "ternary" : "if", arms, fallback }
  }

  for (const head of heads) {
    if (consumed.has(head)) continue
    const decision = ts.isSwitchStatement(head) ? readSwitch(head) : readChain(head)
    if (!decision || decision.arms.length < 2) continue
    const { arms } = decision
    if (new Set(arms.map((a) => a.value)).size !== arms.length) continue
    const test = arms[0].test, input = key(test)
    const traceable = !!input && arms.every((a) => key(a.test)?.identity === input.identity)
    const site = at(head)
    byHead.set(head, {
      ...decision,
      id: byHead.size,
      site,
      test,
      touched: site.changed || arms.some((a) => a.result && ctx.hit(a.result)),
      traceable,
      root: traceable ? input.identity : null,
      origins: traceable ? [...origins(input)] : [],
    })
  }
  return { byHead, at, declaration, callee, blank, key, mutated, sources, remember }
}

module.exports = { readDecisions, member, property, isConst, constant, pathBinding }
