"use strict"
// Map every transfer position back to its containing AST operation.
const assert = require("node:assert/strict"),
  path = require("node:path")
const ts = require("typescript")
const K = ts.SyntaxKind
const { enumerate } = require("./transfers.cjs")
const { walk: next, clean: text, expr } = require("./context.cjs")
function annotate({ side, checker: tc, file, inSnapshot: local, changedSources, declaration }, all) {
  const loc = (n) => file(n) + ":" + (1 + n.getSourceFile().getLineAndCharacterOfPosition(n.getStart()).line)
  const id = (n) => file(n) + "@" + n.getStart() + "-" + n.getEnd() + "#" + n.kind
  const unique = (xs) => [...new Set(xs)].sort()
  const isFn = (n) => !!n && ts.isFunctionLike(n) && n.body
  const isAttr = (n) => ts.isJsxAttribute(n) || ts.isJsxSpreadAttribute(n)
  const isElement = (n) => ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)
  const isCall = (n) => ts.isCallExpression(n) || ts.isNewExpression(n)
  const isDef = (n) => ts.isVariableDeclaration(n)
  const key = (x) => [x.file, x.start, x.end, x.kind].join("|")
  const positions = new Map(all.map((r) => [key(r), r]))
  assert.equal(positions.size, all.length, "Duplicate transfer position")
  const anchors = new Map(),
    units = new Map(),
    assigned = new Set()
  function decl(v) {
    const d = declaration(v)
    if (local(d)) return d
  }
  function fnLabel(n) {
    if (n.name) return text(n.name)
    const p = n.parent
    if (isDef(p) || ts.isPropertyAssignment(p)) return text(p.name)
    if (ts.isJsxExpression(p) && isAttr(p.parent))
      return text(p.parent.parent.parent.tagName) + "." + text(p.parent.name)
    if (isCall(p)) return text(p.expression) + "::callback"
    return "<anonymous>"
  }
  function scope(n) {
    const names = []
    for (let p = n.parent; p; p = p.parent) if (isFn(p)) names.unshift(fnLabel(p))
    return names.join("/") || "<module>"
  }
  function anchor(n) {
    // Stop at the first semantic boundary. The body of a callback has its own operations.
    for (let a = n; a; a = a.parent) {
      if (isAttr(a)) return a.parent.parent
      if (isDef(a) || ts.isReturnStatement(a) || ts.isExpressionStatement(a)) return a
      if (ts.isArrowFunction(a) && !ts.isBlock(a.body)) return a.body
      if (ts.isForStatement(a)) return a.condition || n
      if (ts.isIfStatement(a) || ts.isForOfStatement(a) || ts.isWhileStatement(a)) return a.expression
      if (isFn(a) || ts.isBlock(a)) return n
    }
    return n
  }
  function body(a) {
    if (ts.isReturnStatement(a) || ts.isExpressionStatement(a)) return expr(a.expression)
    if (isDef(a)) return expr(a.initializer) || a
    return expr(a)
  }
  function role(a) {
    if (isDef(a)) return isFn(a.initializer) ? "function" : "binding"
    if (ts.isReturnStatement(a) || (ts.isArrowFunction(a.parent) && a === a.parent.body)) return "result"
    if (isElement(a)) return "element"
    if (ts.isExpressionStatement(a) && ts.isBinaryExpression(a.expression)) return "write"
    return "operation"
  }
  function classify(a) {
    const x = body(a),
      r = role(a)
    if (isDef(a)) return text(a.name)
    if (isElement(a)) return text(a.tagName)
    if (r === "result") return scope(a) + " / return"
    if (r === "write") return text(x.left)
    if (isCall(x)) return text(x.expression)
    return text(x).slice(0, 72)
  }
  function readNames(a) {
    const names = new Set(),
      localDefs = [],
      fns = [],
      fixed = [],
      members = []
    const x = body(a)
    next(x, (z) => {
      if (isFn(z) || ts.isJsxElement(z) || ts.isJsxFragment(z)) return false
      if (z !== x && isElement(z)) return false
      if (ts.isStringLiteral(z) && z.text.length < 70) fixed.push(z.text)
      if (ts.isPropertyAccessExpression(z) && ts.isIdentifier(z.expression)) members.push(text(z))
      if (isCall(z)) fns.push(text(z.expression))
      if (!ts.isIdentifier(z)) return
      if (
        (ts.isPropertyAccessExpression(z.parent) && z.parent.name === z) ||
        (ts.isPropertyAssignment(z.parent) && z.parent.name === z) ||
        (isAttr(z.parent) && z.parent.name === z)
      )
        return
      const d = decl(z)
      if (d && isDef(d) && d.initializer && !isFn(d.initializer)) {
        names.add(text(z))
        localDefs.push(id(d))
      }
    })
    return {
      references: unique(localDefs),
      inputs: [...names],
      ops: unique(fns),
      literal: unique(fixed),
      member: unique(members),
    }
  }
  function callee(a) {
    const x = body(a)
    if (!isCall(x)) return null
    const f = x.expression,
      d = decl(ts.isPropertyAccessExpression(f) ? f.name : f)
    if (d && (isFn(d) || (isDef(d) && isFn(d.initializer))))
      return { mode: "local", target: id(d), name: text(d.name) || text(f), at: loc(d) }
    const lib = tc.getResolvedSignature(x)?.declaration
    if (lib && !local(lib) && /^lib\..*\.d\.ts$/.test(path.basename(lib.getSourceFile().fileName))) {
      const k = ts.isPropertyAccessExpression(f) ? text(f.name) : text(f)
      return {
        mode: "standard",
        target: path.basename(lib.getSourceFile().fileName) + "@" + lib.getStart(),
        name: k,
      }
    }
    return null
  }
  function guardList(n) {
    const guards = []
    for (let p = n.parent, x = n; p; x = p, p = p.parent) {
      if (isFn(p)) break
      if (ts.isIfStatement(p) && p.expression !== x)
        guards.push([p.thenStatement === x ? "if" : "else", text(p.expression), loc(p)])
      if (ts.isConditionalExpression(p) && p.condition !== x)
        guards.push([p.whenTrue === x ? "if" : "else", text(p.condition), loc(p)])
      if (ts.isBlock(p)) {
        for (const s of p.statements) {
          if (s === x) break
          if (!ts.isIfStatement(s) || s.elseStatement) continue
          const tail = ts.isBlock(s.thenStatement) ? s.thenStatement.statements.at(-1) : s.thenStatement
          if (tail && (ts.isReturnStatement(tail) || ts.isThrowStatement(tail)))
            guards.push(["after", text(s.expression), loc(s)])
        }
      }
    }
    return guards.reverse()
  }

  for (const [name, sf] of changedSources) {
    enumerate(sf, (x) => {
      const n = x.node,
        r = positions.get(key({ file: name, start: n.getStart(), end: n.getEnd(), kind: x.kind }))
      if (!r) return
      const a = anchor(x.kind === "argument" ? x.container : n),
        ak = id(a)
      if (!units.has(ak)) {
        const d = isElement(a) ? decl(a.tagName) : null
        const elem = d ? file(d) + "::" + text(d.name) : null
        anchors.set(ak, a)
        units.set(ak, {
          key: ak,
          kind: role(a),
          side,
          file: file(a),
          owner: scope(a),
          line: loc(a),
          name: classify(a),
          element: elem,
          target: callee(a),
          guards: guardList(a),
          ...readNames(a),
          members: [],
          ports: [],
          allReads: [],
          parent: null,
        })
      }
      assert(!assigned.has(r.position))
      assigned.add(r.position)
      const unit = units.get(ak)
      unit.members.push(r.position)
      if (x.kind === "jsx") unit.ports.push(r.target.name)
    })
    next(sf, (n) => {
      if (!ts.isIdentifier(n)) return
      if (ts.isPropertyAccessExpression(n.parent) && n.parent.name === n) return
      const d = decl(n)
      if (!d || !isDef(d) || d.name === n || !units.has(id(d))) return
      const root = anchor(n)
      const key = id(d),
        v = units.get(key)
      v.allReads.push({ key: id(root), at: loc(n) })
    })
  }
  for (const [k, n] of anchors) {
    const u = units.get(k)
    // For method calls keep the identity of the receiver declaration. Do not
    // merge different receivers solely because an imported API is the same.
    const value = body(n)
    let recv = null
    if (isCall(value) && ts.isPropertyAccessExpression(value.expression)) recv = value.expression.expression
    if (
      u.kind === "write" &&
      (ts.isPropertyAccessExpression(value.left) || ts.isElementAccessExpression(value.left))
    )
      recv = value.left.expression
    while (recv && (ts.isPropertyAccessExpression(recv) || ts.isElementAccessExpression(recv)))
      recv = recv.expression
    const d = recv && ts.isIdentifier(recv) ? decl(recv) : null
    if (d && isDef(d)) u.receiver = id(d)
    if (isCall(value)) {
      u.opName = text(value.expression)
      u.args = (value.arguments || []).map((y) => (ts.isStringLiteral(y) ? y.text : null))
    }
    if (isDef(n) && n.initializer && isFn(n.initializer)) u.subscope = fnLabel(n.initializer)
    if (isDef(n) && n.initializer) {
      const v = expr(n.initializer)
      if (
        ts.isBinaryExpression(v) &&
        [K.AmpersandAmpersandToken, K.BarBarToken].includes(v.operatorToken.kind)
      )
        u.predicate = true
    }
    let up = ts.findAncestor(n, isFn)
    if (up && ts.isJsxExpression(up.parent) && isAttr(up.parent.parent)) {
      const a = up.parent.parent
      if (units.has(id(a.parent.parent))) u.inAttribute = id(a.parent.parent)
    }
    if (up && isCall(up.parent) && units.has(id(up.parent.parent))) u.inCallback = id(up.parent.parent)
    u.ports = unique(u.ports)
    if (isDef(n) && !(n.parent.flags & ts.NodeFlags.Const)) u.mutable = true
    if (isElement(n)) {
      for (let p = n.parent; p; p = p.parent) {
        if (isFn(p)) break
        if (ts.isReturnStatement(p)) {
          u.parent = units.has(id(p)) ? id(p) : null
          break
        }
        if (ts.isJsxElement(p) && p.openingElement !== n) break
      }
    }
    if (ts.isArrowFunction(n.parent) && n.parent.body === n && ts.isJsxExpression(n.parent.parent)) {
      const attr = n.parent.parent.parent
      if (isAttr(attr) && units.has(id(attr.parent.parent))) u.callbackOf = id(attr.parent.parent)
    }
    if (ts.isReturnStatement(n)) {
      const p = ts.findAncestor(n, isFn)
      if (p && isDef(p.parent) && units.has(id(p.parent))) u.declaredBy = id(p.parent)
    }
  }
  assert.equal(assigned.size, positions.size, "Missing transfer position")
  const first = (unit) => unit.members.reduce((a, b) => Math.min(a, b))
  return [...units.values()].sort((a, b) => first(a) - first(b))
}
module.exports = { annotate }
