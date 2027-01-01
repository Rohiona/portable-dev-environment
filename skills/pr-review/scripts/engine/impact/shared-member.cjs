"use strict"

const ts = require("typescript")
const { createHash } = require("node:crypto")
const { expr, walk } = require("./context.cjs")
const { fnName, nearest, testFile } = require("./contract-ports.cjs")
const { isConst, member, property, constant } = require("./decisions.cjs")
const K = ts.SyntaxKind
const excluded = /(^|\/)(__mocks__|__fixtures__|tests?|test-support|fixtures?|testing|specs?|e2e|mocks?|stories)\/|(^|[/.])(tests?|spec|fake|stories|mock)\./i
const production = (ctx, sf) => ctx.local(sf) && !sf.parseDiagnostics.length &&
  !testFile(ctx.file(sf)) && !excluded.test(ctx.file(sf))

// Only a literal key on the exact object binding establishes a link. Types
// alone cannot identify a value, e.g. two objects satisfying the same type.
function changedMembers(ctx, tools) {
  const objects = new Map(), keys = new Set()
  for (const sf of ctx.changedSources.values()) {
    if (!production(ctx, sf)) continue
    const lines = ctx.changes.get(ctx.file(sf))
    let first = 0
    for (const st of sf.statements) {
      if (!ts.isVariableStatement(st)) continue
      for (const d of st.declarationList.declarations) {
        const obj = expr(d.initializer)
        if (!isConst(d) || !ts.isIdentifier(d.name) || !obj || !ts.isObjectLiteralExpression(obj) || !ctx.hit(obj)) continue
        const fields = new Map()
        for (const p of obj.properties) {
          const field = constant(p.name)
          if (field == null) fields.clear() // A spread or computed key could replace an earlier value.
          else if (fields.has(field)) fields.set(field, null)
          else fields.set(field, p)
        }
        const matches = new Map()
        for (const [field, p] of fields) {
          if (!p || field === "__proto__" || !ts.isPropertyAssignment(p) || !ctx.hit(p)) continue
          const site = tools.site(p)
          // Both declarations and changed lines are in source order. Two
          // properties can share the same line, so retain the start index.
          while (first < lines.length && lines[first] < site.line) first++
          let last = first
          while (last < lines.length && lines[last] <= site.end) last++
          const changedLines = lines.slice(first, last)
          const fingerprint = createHash("sha256").update(p.initializer.getText()).digest("hex")
          matches.set(field, { id: tools.key(p), object: d.name.text, field, site, changedLines, fingerprint })
          keys.add(field)
        }
        if (matches.size) objects.set(d, matches)
      }
    }
  }
  return { objects, keys }
}

function truth(ctx, value, fallback = null) {
  const n = expr(value)
  if (!n) return "conditional"
  if (ts.isVoidExpression(n) || (ts.isIdentifier(n) && n.text === "undefined" && !ctx.declaration(n))) return fallback
  if (n.kind === K.FalseKeyword || n.kind === K.NullKeyword) return null
  if (ts.isStringLiteralLike(n)) return n.text ? "explicit" : null
  if (ts.isNumericLiteral(n)) return Number(n.text) ? "explicit" : null
  if (n.kind === K.TrueKeyword || ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n) || ts.isJsxFragment(n) ||
      ts.isArrayLiteralExpression(n) || ts.isObjectLiteralExpression(n) || ts.isFunctionLike(n)) return "explicit"
  return "conditional"
}

// The guard must require the *value* of a component prop to be truthy.
// A local of the same name, or a test of some other object's field, does not.
function requiredProp(ctx, fn, read, site) {
  const p = fn.parameters[0]
  function condition(test, positive) {
    if (!p || p.dotDotDotToken) return
    let n = expr(test)
    while (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken) {
      positive = !positive
      n = expr(n.operand)
    }
    if (!positive) return
    let prop, fallback
    if (member(n) && ts.isIdentifier(expr(n.expression)) && ts.isIdentifier(p.name) && ctx.declaration(expr(n.expression)) === p)
      prop = property(n)
    if (ts.isIdentifier(n)) {
      const b = ctx.declaration(n)
      if (!b || !ts.isBindingElement(b) || b.dotDotDotToken || !ts.isObjectBindingPattern(b.parent)) return
      const d = b.parent.parent
      if (d !== p && !(isConst(d) && d.initializer && ts.isIdentifier(expr(d.initializer)) &&
          ctx.declaration(expr(d.initializer)) === p)) return
      prop = constant(b.propertyName || b.name)
      fallback = b.initializer && truth(ctx, b.initializer)
    }
    if (prop && !["key", "ref"].includes(prop)) return { prop, guard: site(test), fallback }
  }
  for (let child = read; child !== fn; child = child.parent) {
    const a = child.parent
    let result
    if (ts.isBinaryExpression(a) && a.right === child &&
        [K.AmpersandAmpersandToken, K.BarBarToken].includes(a.operatorToken.kind))
      result = condition(a.left, a.operatorToken.kind === K.AmpersandAmpersandToken)
    if (ts.isConditionalExpression(a) && a.condition !== child) result = condition(a.condition, a.whenTrue === child)
    if (ts.isIfStatement(a) && a.expression !== child) result = condition(a.expression, a.thenStatement === child)
    if (ts.isBlock(a)) {
      for (const st of a.statements) {
        if (st === child) break
        if (!ts.isIfStatement(st) || st.elseStatement) continue
        const then = st.thenStatement
        const single = ts.isBlock(then) && then.statements.length === 1 ? then.statements[0] : then
        if (ts.isReturnStatement(single) && (result = condition(st.expression, false))) break
      }
    }
    if (result) return result
  }
  return { prop: null, guard: null }
}

// Inspect attributes in overwrite order. A rest binding forwards only keys
// that its own parameter did not consume.
function supply(ctx, node, prop, fallback) {
  if (!prop) return "explicit"
  const attrs = node.attributes.properties
  for (let i = attrs.length - 1; i >= 0; --i) {
    const a = attrs[i]
    if (ts.isJsxAttribute(a)) {
      if (a.name.getText() !== prop) continue
      const v = a.initializer
      return v ? truth(ctx, ts.isJsxExpression(v) ? v.expression : v, fallback) : "explicit"
    }
    const value = expr(a.expression)
    if (ts.isObjectLiteralExpression(value)) {
      for (let j = value.properties.length - 1; j >= 0; --j) {
        const field = value.properties[j], key = constant(field.name)
        if (key == null) return "unknown"
        if (key === prop) return ts.isPropertyAssignment(field) ? truth(ctx, field.initializer, fallback) : "conditional"
      }
      continue
    }
    const owner = nearest(node), p = owner?.parameters[0]
    if (!ts.isIdentifier(value) || !p || p.dotDotDotToken || !fnName(owner)) return "unknown"
    const d = ctx.declaration(value)
    const forward = () => attrs.slice(0, i).some((prev) =>
      ts.isJsxSpreadAttribute(prev) || prev.name.getText() === prop) ? "unknown" : owner
    if (d === p && ts.isIdentifier(p.name)) return forward()
    if (!d || !ts.isBindingElement(d) || !d.dotDotDotToken || !ts.isObjectBindingPattern(d.parent) ||
        d.parent !== p.name) return "unknown"
    const taken = d.parent.elements.filter((b) => b !== d).map((b) => constant(b.propertyName || b.name))
    if (taken.includes(prop)) continue
    if (taken.includes(null)) return "unknown"
    return forward()
  }
  return fallback || null
}

function scan(ctx, tools) {
  const { objects, keys } = changedMembers(ctx, tools)
  if (!objects.size) return []
  const { site, key, register, resolve } = tools
  const uses = [], openings = [], calls = new Map()
  function inspect(n) {
    if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
      if (!(ts.isIdentifier(n.tagName) && /^[a-z]/.test(n.tagName.text))) openings.push(n)
      return
    }
    if (!member(n) || !keys.has(property(n))) return
    const receiver = expr(n.expression)
    if (!ts.isIdentifier(receiver) && !ts.isPropertyAccessExpression(receiver)) return
    const symbol = ctx.checker.getSymbolAtLocation(receiver)
    if (symbol?.flags & ts.SymbolFlags.Alias && ctx.checker.getTypeOnlyAliasDeclaration(symbol)) return
    const match = objects.get(ctx.declaration(receiver))?.get(property(n))
    if (!match) return
    const attr = ts.findAncestor(n.parent, (a) => ts.isJsxAttribute(a) || ts.isJsxSpreadAttribute(a) ||
      ts.isFunctionLike(a) || ts.isJsxElement(a))
    if (!attr || !(ts.isJsxAttribute(attr) || ts.isJsxSpreadAttribute(attr))) return
    const fn = nearest(attr)
    if (!fn || !fnName(fn)) return
    const { guard, prop, fallback } = requiredProp(ctx, fn, n, site)
    const fact = { ...match, id: match.id + ">" + key(n), owner: register(fn), component: fnName(fn),
      ownerChanged: ctx.hit(fn), use: site(attr), guard, prop }
    uses.push({ fn, fallback, fact })
  }
  for (const sf of ctx.program.getSourceFiles()) {
    if (sf.languageVariant === ts.LanguageVariant.JSX && production(ctx, sf)) walk(sf, inspect)
  }
  if (!uses.length) return []
  for (const node of openings) {
    const fn = resolve(node.tagName)
    if (!fn) continue
    if (!calls.has(fn)) calls.set(fn, [])
    calls.get(fn).push(node)
  }

  // Alternate returns can forward to the same component. Keep both sites
  // without counting the outer caller twice. Bound cycles and fan-out.
  let work = 2_000_000, remaining = 16 * 1024 * 1024
  return uses.map(({ fn, fallback, fact }) => {
    const callers = new Map(), active = new Set()
    function follow(target, via) {
      if (active.has(target) || via.length > 8) return
      active.add(target)
      for (const node of calls.get(target) || []) {
        if (--work < 0) throw Error("Shared member traversal limit exceeded")
        const value = supply(ctx, node, fact.prop, fallback)
        if (!value) continue
        if (typeof value !== "string" && calls.has(value)) {
          follow(value, [node, ...via])
          continue
        }
        if (!callers.has(node)) callers.set(node, { site: site(node), via: new Map(), changed: ctx.hit(node),
          certainty: typeof value === "string" ? value : "unknown" })
        const path = callers.get(node).via
        for (const v of via) path.set(v, site(v))
      }
      active.delete(target)
    }
    follow(fn, [])
    fact.callers = [...callers.values()].map((c) => ({ ...c, via: [...c.via.values()] }))
    remaining -= Buffer.byteLength(JSON.stringify(fact))
    if (remaining < 0) throw Error("Shared member evidence limit exceeded")
    return fact
  })
}

module.exports = { scan }
