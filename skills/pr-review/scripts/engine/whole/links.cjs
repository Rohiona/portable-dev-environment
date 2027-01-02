"use strict"

const ts = require("typescript")
const { expr, walk } = require("../impact/context.cjs")
const { fn } = require("./syntax.cjs")

const k = ts.SyntaxKind
const literal = (n) => !!n && (ts.isStringLiteralLike(n) || ts.isNumericLiteral(n))

function ownerOf(n) {
  for (let p = n.parent; p; p = p.parent) if (fn(p)) return p
}

function* guards(node, owner) {
  for (let n = node; n && n !== owner && n.parent; n = n.parent) {
    const p = n.parent
    if (ts.isIfStatement(p) && p.expression !== n) yield [p.expression, p.thenStatement === n]
    if (ts.isConditionalExpression(p) && p.condition !== n) yield [p.condition, p.whenTrue === n]
    if (ts.isBinaryExpression(p) && p.right === n) {
      const op = p.operatorToken.kind
      if (op === k.AmpersandAmpersandToken || op === k.BarBarToken)
        yield [p.left, op === k.AmpersandAmpersandToken]
    }
    if (ts.isCaseClause(p) && n !== p.expression) yield [p.expression, true]
  }
}

// A resolved zero-argument producer can link separate guards. For x && y
// only its true branch requires both terms (and conversely for x || y).
function gates({ edge, resolve, localDecl }, node, test, yes) {
  const seen = new Set()
  function source(value, polarity) {
    const e = expr(value)
    if (!e || seen.has(e) || seen.size > 16) return
    seen.add(e)
    if (ts.isPrefixUnaryExpression(e) && e.operator === k.ExclamationToken) {
      source(e.operand, !polarity)
    } else if (ts.isBinaryExpression(e)) {
      const op = e.operatorToken.kind
      if ((op === k.AmpersandAmpersandToken && polarity) || (op === k.BarBarToken && !polarity)) {
        source(e.left, polarity)
        source(e.right, polarity)
      }
    } else if (ts.isIdentifier(e)) {
      const d = localDecl(e)
      if (d && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const)
        source(d.initializer, polarity)
    } else if (ts.isCallExpression(e) && !e.arguments.length) {
      for (const target of resolve(e.expression)) edge(node, target, polarity ? "GATE_ON" : "GATE_OFF")
    }
  }
  source(test, yes)
}

function rejection({ edge, localDecl }, node, condition) {
  // Predicate callbacks inside a guard can carry the actual rejection test.
  walk(condition, (n) => {
    if (!ts.isBinaryExpression(n)) return
    const op = n.operatorToken.kind
    if (op !== k.EqualsEqualsEqualsToken && op !== k.EqualsEqualsToken) return
    const value = literal(n.left) ? n.left : literal(n.right) ? n.right : null
    if (!value) return
    edge(node, value, "REJECT_TEST")
    const test = expr(value === n.left ? n.right : n.left)
    if (ts.isPropertyAccessExpression(test)) edge(value, test.name, "CHECKS_FIELD")
    if (ts.isElementAccessExpression(test) && literal(test.argumentExpression))
      edge(value, test.argumentExpression, "CHECKS_FIELD")
    if (!ts.isIdentifier(test)) return
    const d = localDecl(test)
    if (!d) return
    if (ts.isBindingElement(d)) edge(value, d.propertyName || d.name, "CHECKS_FIELD")
    // A named-key lookup followed by a predicate over its results.
    const parent = ownerOf(d)?.parent
    if (!parent || !ts.isCallExpression(parent)) return
    const callee = parent.expression
    if (ts.isPropertyAccessExpression(callee) && ts.isCallExpression(callee.expression)) {
      for (const key of callee.expression.arguments)
        if (ts.isStringLiteralLike(key)) edge(value, key, "LOOKUP_FIELD")
    }
  })
}

// Preserve the actual return boundary. A field in a local object or in a
// nested call's argument is not evidence that the function yields that field.
function returnedField(n, edge) {
  if (!ts.isIdentifier(n.name) && !ts.isStringLiteralLike(n.name)) return
  const owner = ownerOf(n)
  if (!owner) return
  let p = n.parent
  while (p !== owner && !ts.isReturnStatement(p)) {
    if (ts.isCallExpression(p) || ts.isNewExpression(p) || ts.isVariableDeclaration(p)) return
    p = p.parent
  }
  if (p === owner && ts.isBlock(owner.body)) return
  edge(owner, n, "YIELDS_FIELD")
  if (ts.isPropertyAssignment(n) && literal(n.initializer)) {
    edge(owner, n, "PRODUCES")
    edge(n, n.initializer, "FIELD_VALUE")
  }
}

function links(graph) {
  const { files, owners, calls, jsx, events, resolve, localDecl, edge } = graph
  for (const sf of files) {
    walk(sf, (n) => {
      if (ts.isIdentifier(n)) {
        const d = localDecl(n)
        if (d && d.name !== n) edge(n, d, "REF")
      }
      if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n)) {
        const mod = n.moduleSpecifier && localDecl(n.moduleSpecifier)
        if (mod && ts.isSourceFile(mod)) edge(sf, mod, "IMPORT")
      }
      if (ts.isPropertyAssignment(n) || ts.isShorthandPropertyAssignment(n)) returnedField(n, edge)
      if (ts.isCaseClause(n) && literal(n.expression)) {
        const owner = ownerOf(n)
        if (owner) {
          edge(owner, n.expression, "CASE_VALUE")
          edge(n.expression, n.parent.parent.expression, "CASE_KEY")
        }
      }
    })
  }

  let unlinked = 0
  for (const call of calls) {
    edge(owners.get(call), call, "INVOKES")
    const targets = resolve(call.expression)
    if (!targets.length) unlinked++
    for (const target of targets) edge(call, target, "CALLS")
    for (const arg of call.arguments || []) {
      const callback = expr(arg)
      if (fn(callback)) edge(call, callback, "CALLBACK")
      walk(arg, (n) => {
        if (fn(n)) return false
        if (ts.isCallExpression(n)) edge(call, n, "ARG_CALL")
      })
    }
  }
  for (const tag of jsx) {
    edge(owners.get(tag), tag, "MARKUP")
    for (const target of resolve(tag.tagName)) edge(tag, target, "RENDERS")
  }
  for (const event of events) {
    const init = expr(event.initializer)
    const value = init && ts.isJsxExpression(init) ? init.expression : init
    if (!value) continue
    edge(owners.get(event), event, "HANDLER")
    for (const target of resolve(value)) edge(event, target, "HANDLES")
  }
  for (const [node, owner] of owners) {
    for (const [test, yes] of guards(node, owner)) {
      edge(node, test, yes ? "IF_TRUE" : "IF_FALSE")
      gates(graph, node, test, yes)
      if (yes && ts.isThrowStatement(node)) rejection(graph, node, test)
    }
  }
  return unlinked
}

module.exports = { links }
