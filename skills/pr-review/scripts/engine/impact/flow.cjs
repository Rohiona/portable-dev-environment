"use strict"
const ts = require("typescript")
const { walk: visit, expr: unwrap } = require("./context.cjs")
const { signature } = require("./shape.cjs")
const K = ts.SyntaxKind
const short = (n) => n.getText().replace(/\s+/g, " ").slice(0, 180)
const constant = (d) => d && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const
const literal = (n) => ts.isIdentifier(n) || ts.isStringLiteralLike(n)
const attr = (n) =>
  ts.isPropertyAccessExpression(n)
    ? n.name.text
    : ts.isElementAccessExpression(n) && ts.isStringLiteralLike(n.argumentExpression)
      ? n.argumentExpression.text
      : null
function localName(f) {
  if (f.name) return short(f.name)
  const p = f.parent
  if (ts.isVariableDeclaration(p) || ts.isPropertyAssignment(p)) return short(p.name)
  if (ts.isCallExpression(p)) return short(p.expression) + "#" + p.arguments.indexOf(f)
  if (ts.isExportAssignment(p)) return "default"
  return "<lambda>"
}
function owner(n) {
  const parts = []
  for (let p = n.parent; p; p = p.parent) {
    if (ts.isFunctionLike(p) || ts.isClassLike(p)) parts.unshift(localName(p))
  }
  return parts.join("/") || "<module>"
}
function exits(n) {
  if (ts.isBlock(n)) n = n.statements.at(-1)
  return n && (ts.isReturnStatement(n) || ts.isThrowStatement(n))
}
// Only direct control dependence. Do not look through an unevaluated nested function.
function guards(call) {
  const out = []
  function add(condition, sense, form) {
    out.push({ condition, sense, form })
  }
  for (let n = call, p = n.parent; p && !ts.isFunctionLike(p); n = p, p = n.parent) {
    if (ts.isIfStatement(p) && p.expression !== n) add(p.expression, p.thenStatement === n, "if")
    if (ts.isConditionalExpression(p) && p.condition !== n) add(p.condition, p.whenTrue === n, "?:")
    if (ts.isBinaryExpression(p) && p.right === n) {
      if (p.operatorToken.kind === K.AmpersandAmpersandToken) add(p.left, true, "&&")
      if (p.operatorToken.kind === K.BarBarToken) add(p.left, false, "||")
    }
    if (ts.isBlock(p)) {
      for (const s of p.statements) {
        if (s === n) break
        if (!ts.isIfStatement(s)) continue
        const a = !!exits(s.thenStatement),
          b = !!(s.elseStatement && exits(s.elseStatement))
        if (a !== b) add(s.expression, !a, "early return")
      }
    }
  }
  return out
}
// Start from guarded calls and walk back to comparisons. Keep untouched routes
// so callers can pair a guard across revisions even when only one side changed.
function scan({ program, file, local, hit, declaration: getDeclaration }, opts = {}) {
  const loc = (n) => {
    const sf = n.getSourceFile(),
      start = n.getStart(),
      end = n.getEnd()
    const from = sf.getLineAndCharacterOfPosition(start).line + 1,
      to = sf.getLineAndCharacterOfPosition(end - 1).line + 1
    const f = file(n)
    return { file: f, line: from, last: to, start, end, changed: hit(n) }
  }
  function declaration(n) {
    const d = getDeclaration(n)
    return local(d) ? d : null
  }
  const functions = new Map(),
    ins = new Map(),
    sites = [],
    gaps = []
  function fnOf(n) {
    let v = unwrap(n)
    const seen = new Set()
    while (v && !seen.has(v)) {
      seen.add(v)
      if (ts.isFunctionLike(v) && v.body) return v
      if (!ts.isIdentifier(v) && !ts.isPropertyAccessExpression(v)) return
      const d = declaration(ts.isIdentifier(v) ? v : v.name)
      if (!d) return
      if (ts.isFunctionLike(d) && d.body) return d
      if (constant(d)) v = unwrap(d.initializer)
      else if (ts.isExportAssignment(d)) v = unwrap(d.expression)
      else return
    }
  }
  const stats = { files: 0, localCalls: 0, unknownCalls: 0, guards: 0, expanded: 0 }
  const key = (n) => file(n) + "@" + n.getStart()
  const maxDepth = opts.maxDepth ?? 12,
    maxInputs = opts.maxInputs ?? 80,
    maxNodes = opts.maxNodes ?? 400
  function gap(n, reason) {
    if (gaps.length < 10000) gaps.push({ at: loc(n), reason })
    else stats.truncated = true
  }
  function acceptInput(f, n) {
    if (!ins.has(f)) ins.set(f, [])
    ins.get(f).push(n)
  }
  function identity(f) {
    const id = file(f) + "::" + owner(f) + "::" + localName(f)
    if (!functions.has(id)) functions.set(id, new Set())
    functions.get(id).add(key(f))
    return id
  }
  for (const sf of program.getSourceFiles()) {
    if (!local(sf)) continue
    stats.files++
    if (sf.parseDiagnostics.length) {
      gap(sf, "parse")
      continue
    }
    visit(sf, (n) => {
      if (ts.isFunctionLike(n) && n.body) identity(n)
      if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
        const fn = fnOf(n.tagName)
        if (fn) acceptInput(fn, n)
      } else if (ts.isCallExpression(n)) {
        const fn = fnOf(n.expression)
        if (!fn) {
          stats.unknownCalls++
          return
        }
        stats.localCalls++
        acceptInput(fn, n)
        const contexts = guards(n)
        if (contexts.length) sites.push({ call: n, fn, contexts })
      }
    })
  }
  // Preserve non-local names; alpha-rename only local bindings, keeping property/field keys.
  function normalize(node) {
    return signature(node, (id) => {
      const d = declaration(id)
      if (
        d &&
        (ts.isParameter(d) || ts.isBindingElement(d) || ts.isVariableDeclaration(d)) &&
        ts.findAncestor(d, ts.isFunctionLike)
      )
        return d
    })
  }
  function step(kind, n, detail) {
    return { kind, detail, at: loc(n) }
  }
  function pick(input, param, prop) {
    const index = param.parent.parameters.indexOf(param)
    if (index < 0 || param.dotDotDotToken || param.initializer) return
    if (ts.isCallExpression(input)) {
      if (input.arguments.slice(0, index + 1).some(ts.isSpreadElement)) return
      const arg = input.arguments[index]
      if (!arg) return
      if (!prop)
        return {
          value: arg,
          step: step("argument", arg, short(input.expression) + " → " + short(param.name)),
        }
      const object = unwrap(arg)
      if (!ts.isObjectLiteralExpression(object)) return
      for (const it of object.properties.slice().reverse()) {
        if (ts.isSpreadAssignment(it) || !it.name || !literal(it.name)) return
        if (it.name.text === prop) {
          const value = ts.isPropertyAssignment(it)
            ? it.initializer
            : ts.isShorthandPropertyAssignment(it)
              ? it.name
              : null
          if (value) return { value, step: step("field", it, short(input.expression) + "." + prop) }
          return
        }
      }
    } else if (prop && index === 0) {
      for (const it of input.attributes.properties.slice().reverse()) {
        if (ts.isJsxSpreadAttribute(it)) return
        if (it.name.getText() !== prop) continue
        if (!it.initializer || !ts.isJsxExpression(it.initializer) || !it.initializer.expression) return
        return { value: it.initializer.expression, step: step("jsx", it, short(input.tagName) + "." + prop) }
      }
    }
  }
  function soleReturn(fn) {
    if (fn.asteriskToken || fn.modifiers?.some((x) => x.kind === K.AsyncKeyword)) return
    if (!ts.isBlock(fn.body)) return fn.body
    const list = fn.body.statements
    if (list.length === 1 && ts.isReturnStatement(list[0])) return list[0].expression
  }
  // Resolve atomically: a simple-return helper has a specific call context.
  // A guard inside a component can have multiple callers; keep those routes distinct.
  const routes = []
  for (const { call, fn, contexts } of sites)
    for (const ctx of contexts) {
      stats.guards++
      let fuel = maxNodes
      const callee = identity(fn)
      function visitSource(value, sense, steps, stack, bound) {
        const n = unwrap(value)
        if (!n) return
        if (--fuel < 0 || steps.length > maxDepth) {
          gap(n, "limit")
          return
        }
        if (stack.has(n)) {
          gap(n, "cycle")
          return
        }
        const next = new Set(stack)
        next.add(n)
        const follow = (v, s, more, scope = bound) =>
          visitSource(v, s, more ? [more, ...steps] : steps, next, scope)
        if (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken)
          return follow(n.operand, !sense, step("not", n, "!"))
        const sig = normalize(n)
        if (sig) {
          const p = loc(n),
            parent = n.parent
          const binding = ts.isVariableDeclaration(parent) && ts.isIdentifier(parent.name) ? parent : null
          const rootName = binding ? binding.name.text : ""
          const startSite = key(n)
          const guard = step(ctx.form, ctx.condition, short(ctx.condition))
          const last = step("call", call, short(call.expression))
          const hops = [...steps, guard, last]
          const origin = file(n) + "::" + owner(n)
          const route = {
            shape: sig.key,
            comparisons: sig.comparisons,
            source: p,
            expression: n.getText(),
            rootName,
            origin,
            sourceId: startSite,
            branch: sense ? "true" : "false",
            hops,
            callee,
            calleeLocal: key(fn),
            declaration: loc(fn.name || fn.parent.name || fn),
            name: localName(fn),
            touched: p.changed || hops.some((h) => h.at.changed),
          }
          routes.push(route)
          return
        }
        if (ts.isCallExpression(n)) {
          const fn = fnOf(n.expression),
            ret = fn && soleReturn(fn)
          if (!ret) {
            gap(n, "nontrivial result")
            return
          }
          const scope = new Map(bound)
          scope.set(fn, n)
          return follow(ret, sense, step("return", n, short(n.expression)), scope)
        }
        const field = attr(n)
        const id = field ? unwrap(n.expression) : n
        if (!ts.isIdentifier(id)) {
          gap(n, "unsupported predicate")
          return
        }
        const d = declaration(id)
        if (!d) {
          gap(n, "symbol")
          return
        }
        if (constant(d) && d.initializer && !field) {
          return follow(d.initializer, sense, step("const", d, short(d.name)))
        }
        let param = d,
          prop = field
        if (ts.isBindingElement(d) && !field && ts.isObjectBindingPattern(d.parent)) {
          if (d.dotDotDotToken || d.initializer || !literal(d.propertyName || d.name)) {
            gap(n, "dynamic binding")
            return
          }
          param = d.parent.parent
          prop = (d.propertyName || d.name).text
        }
        if (!ts.isParameter(param)) {
          gap(n, "not a fixed binding")
          return
        }
        const ownerFn = param.parent,
          explicit = bound.get(ownerFn)
        if (!ts.isFunctionLike(ownerFn) || !ownerFn.body) return
        if (!ts.isIdentifier(param.name) && !ts.isBindingElement(d)) {
          gap(n, "unsupported parameter")
          return
        }
        const callers = explicit ? [explicit] : ins.get(ownerFn) || []
        if (!callers.length) {
          gap(n, "no local caller")
          return
        }
        if (callers.length > maxInputs) {
          gap(n, "fanout limit")
          return
        }
        for (const input of callers) {
          if (fuel <= 0) {
            gap(n, "limit")
            break
          }
          const link = pick(input, param, prop)
          if (!link) {
            gap(input, "unresolved argument")
            continue
          }
          stats.expanded++
          const callerScope = new Map(bound)
          callerScope.delete(ownerFn)
          follow(link.value, sense, link.step, callerScope)
        }
      }
      visitSource(ctx.condition, ctx.sense, [], new Set(), new Map())
    }
  for (const r of routes) r.ambiguous = functions.get(r.callee).size !== 1 || r.callee.includes("<lambda>")
  return { routes, stats, gaps }
}
module.exports = { scan }
