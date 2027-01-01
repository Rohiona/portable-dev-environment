"use strict"

const ts = require("typescript")
const { expr, clean, walk, line } = require("./context.cjs")
const { member, property, isConst, constant, pathBinding } = require("./decisions.cjs")
const K = ts.SyntaxKind
const text = (n) => clean(n).slice(0, 240)
const owner = (n) => ts.findAncestor(n.parent, ts.isFunctionLike)
const fn = (n) => n && ts.isFunctionLike(n) && n.body
const literal = (n) => n && ts.isStringLiteralLike(n) ? n.text : null
const exported = (n) => n.modifiers?.some((m) => m.kind === K.ExportKeyword)

// Keep a single origin per field. A dynamic key or a spread can overwrite it.
function fields(n) {
  if (!n || !ts.isObjectLiteralExpression(n) || n.properties.length > 128) return
  const result = new Map()
  for (const p of n.properties) {
    const name = constant(p.name)
    if (name == null || name === "__proto__" || result.has(name)) return
    if (ts.isPropertyAssignment(p)) result.set(name, p.initializer)
    else if (ts.isShorthandPropertyAssignment(p)) result.set(name, p.name)
    else return
  }
  return result
}

function returned(f) {
  if (!fn(f) || f.asteriskToken) return
  if (!ts.isBlock(f.body)) return f.body
  const last = f.body.statements.at(-1)
  if (last && ts.isReturnStatement(last)) return last.expression
}

function guards(call, site) {
  const out = []
  function add(test, truth) {
    out.push({ site: site(test), text: truth ? text(test) : "!(" + text(test) + ")" })
  }
  function exits(n) {
    if (n && ts.isBlock(n)) n = n.statements.at(-1)
    return n && (ts.isReturnStatement(n) || ts.isThrowStatement(n))
  }
  for (let n = call, p = n.parent; p && !ts.isFunctionLike(p); n = p, p = p.parent) {
    if (ts.isIfStatement(p) && n !== p.expression) add(p.expression, n === p.thenStatement)
    if (ts.isConditionalExpression(p) && n !== p.condition) add(p.condition, n === p.whenTrue)
    if (ts.isBinaryExpression(p) && n === p.right) {
      if (p.operatorToken.kind === K.AmpersandAmpersandToken) add(p.left, true)
      if (p.operatorToken.kind === K.BarBarToken) add(p.left, false)
    }
    if (ts.isBlock(p)) {
      for (const s of p.statements) {
        if (s === n) break
        if (ts.isIfStatement(s) && !!exits(s.thenStatement) !== !!exits(s.elseStatement))
          add(s.expression, !exits(s.thenStatement))
      }
    }
  }
  return out
}

function scan(ctx) {
  const { checker, file, local, inSnapshot, hit } = ctx
  const site = (n) => n ? { file: file(n), line: line(n), end: line(n, true), start: n.getStart() } : null
  const key = (n) => file(n) + "@" + n.getStart()
  function declaration(n) {
    const d = n && ctx.declaration(ts.isPropertyAccessExpression(n) ? n.name : n)
    if (local(d) && !d.getSourceFile().parseDiagnostics.length) return d
  }

  // Resolve only immutable aliases and the actual arguments of a particular
  // invocation. Never load an imported module or evaluate snapshot code.
  function source(node, frame, depth = 0) {
    const n = expr(node)
    if (!n || depth > 12) return
    if (!ts.isIdentifier(n) && !ts.isPropertyAccessExpression(n)) return n
    const d = declaration(n)
    if (isConst(d)) return source(d.initializer, frame, depth + 1)
    if (frame?.has(d)) return source(frame.get(d), frame, depth + 1)
    return fn(d) ? d : n
  }
  function sdk(n, name, modules) {
    if (!n) return false
    const d = ctx.single(checker.getSymbolAtLocation(ts.isPropertyAccessExpression(n) ? n.expression : n))
    if (!d || d.isTypeOnly) return false
    if (ts.isImportSpecifier(d) && !d.parent.parent.isTypeOnly && ts.isIdentifier(n) && (d.propertyName || d.name).text === name)
      return modules.includes(d.parent.parent.parent.moduleSpecifier.text)
    return ts.isNamespaceImport(d) && !d.parent.isTypeOnly && ts.isPropertyAccessExpression(n) && n.name.text === name &&
      modules.includes(d.parent.parent.moduleSpecifier.text)
  }
  function builtin(n, name) {
    if (!n || !ts.isIdentifier(n) || n.text !== name) return false
    const ds = checker.getSymbolAtLocation(n)?.declarations
    return ds?.length && ds.every((d) => !inSnapshot(d) && d.getSourceFile().isDeclarationFile)
  }
  function bind(f, call, frame) {
    if (f.parameters.some((p) => !ts.isIdentifier(p.name) || p.dotDotDotToken || frame.has(p))) return false
    f.parameters.forEach((p, i) => frame.set(p, call.arguments[i]))
    return true
  }

  // Follow the returned expression only. A helper that happens to call the
  // network elsewhere in its body does not establish a request/response pair.
  function trace(node, frame, depth = 0) {
    const n = source(node, frame)
    if (!n || depth > 12) return
    const next = (x) => trace(x, frame, depth + 1)
    if (ts.isAwaitExpression(n)) return next(n.expression)
    if (!ts.isCallExpression(n) || n.arguments.some(ts.isSpreadElement)) return
    const target = source(n.expression, frame)
    if (!target) return
    const arg = (i) => source(n.arguments[i], frame)
    if (sdk(target, "httpsCallable", ["firebase/functions", "@firebase/functions"]))
      return { factory: true, endpoint: literal(arg(1)) }
    if (builtin(target, "fetch")) {
      const options = fields(arg(1))
      const body = source(options?.get("body"), frame)
      if (!body || !ts.isCallExpression(body) || body.arguments.length !== 1 ||
          !ts.isPropertyAccessExpression(body.expression) || body.expression.name.text !== "stringify" ||
          !builtin(body.expression.expression, "JSON")) return
      return { transport: "fetch", endpoint: literal(arg(0)), method: literal(source(options.get("method"), frame)),
        packet: source(body.arguments[0], frame), send: n }
    }
    if (ts.isPropertyAccessExpression(target) && target.name.text === "then") {
      const f = arg(0), value = expr(returned(f))
      if (value && member(value) && declaration(value.expression) === f.parameters[0] && f.parameters.length)
        return next(target.expression)
      return
    }
    if (ts.isCallExpression(target)) {
      const result = next(target)
      if (result?.factory) return { transport: "httpsCallable", endpoint: result.endpoint, packet: arg(0), send: n }
      if (result?.closure) return bind(result.closure, n, frame) ? next(returned(result.closure)) : undefined
      return
    }
    if (!fn(target) || !bind(target, n, frame)) return
    const value = source(returned(target), frame)
    return fn(value) ? { closure: value } : next(value)
  }

  // Member paths are rooted in a declaration or a specific call node. Preserve
  // explicit any assertions across immutable aliases, including destructuring.
  function path(node, root, depth = 0) {
    if (!node || depth > 16) return
    if (node === root) return { parts: [] }
    const follow = (x) => path(x, root, depth + 1)
    if (ts.isAsExpression(node) || ts.isTypeAssertionExpression(node)) {
      const p = follow(node.expression)
      if (p && node.type.kind === K.AnyKeyword) p.cast = node
      return p
    }
    if (ts.isParenthesizedExpression(node) || ts.isAwaitExpression(node) || ts.isNonNullExpression(node))
      return follow(node.expression)
    if (member(node)) {
      const k = property(node), p = follow(node.expression)
      if (p && k != null) return { ...p, parts: [...p.parts, k] }
    } else if (ts.isIdentifier(node)) {
      const b = pathBinding(declaration(node))
      if (!b) return
      const p = b.d === root ? { parts: [] } : isConst(b.d) && follow(b.d.initializer)
      if (p) return { ...p, parts: [...p.parts, ...b.parts] }
    }
  }

  const endpoints = new Map()
  let indexed = false
  function server(endpoint) {
    if (!endpoint) return
    if (!indexed) {
      indexed = true
      for (const sf of ctx.program.getSourceFiles()) {
        if (!local(sf) || sf.parseDiagnostics.length || !sf.text.includes("firebase-functions")) continue
        for (const st of sf.statements) {
          if (!ts.isVariableStatement(st) || !exported(st)) continue
          for (const d of st.declarationList.declarations) {
            const n = expr(d.initializer)
            if (!isConst(d) || !ts.isIdentifier(d.name) || !n || !ts.isCallExpression(n)) continue
            if (!sdk(source(n.expression), "onCall", ["firebase-functions/v2/https", "firebase-functions/https"])) continue
            endpoints.set(d.name.text, endpoints.has(d.name.text) ? null : source(n.arguments.at(-1)))
          }
        }
      }
    }
    const f = endpoints.get(endpoint)
    if (fn(f) && f.parameters.length) return f
  }

  // A routed callable must dispatch on the same selector and pass the
  // corresponding payload. Merely exporting a same-named function is insufficient.
  function handler(f, selector, route, body) {
    const matches = []
    walk(f.body, (n) => {
      if (ts.isFunctionLike(n)) return false
      if (!ts.isCallExpression(n)) return
      const lookup = source(n.expression)
      if (!lookup || !ts.isElementAccessExpression(lookup)) return
      const parts = (arg) => path(arg, f.parameters[0])?.parts
      const same = (arg, name) => {
        const p = parts(arg)
        return p?.length === 2 && p[0] === "data" && p[1] === name
      }
      if (!same(lookup.argumentExpression, selector)) return
      const idx = n.arguments.findIndex((arg) => same(arg, body))
      if (idx < 0) return
      const entry = fields(source(lookup.expression))?.get(route)
      const h = source(entry)
      if (fn(h) && h.parameters[idx]) matches.push({ h, root: h.parameters[idx], prefix: [] })
      // A local adapter may replace a request's data with the routed body.
      if (!h || !ts.isCallExpression(h)) return
      const adapter = source(h.expression), inner = source(returned(adapter))
      const invoke = expr(returned(inner))
      if (!invoke || !ts.isCallExpression(invoke) || !inner.parameters[idx]) return
      const slot = adapter.parameters.indexOf(declaration(invoke.expression))
      const cb = source(h.arguments[slot]), input = expr(invoke.arguments[0])
      if (!fn(cb) || !cb.parameters.length || !input || !ts.isObjectLiteralExpression(input)) return
      const last = input.properties.at(-1)
      if (last && ts.isPropertyAssignment(last) && constant(last.name) === "data" &&
          path(last.initializer, inner.parameters[idx])?.parts.length === 0)
        matches.push({ h: cb, root: cb.parameters[0], prefix: ["data"] })
    })
    if (matches.length === 1) return matches[0]
  }

  // Next-style static route modules. A dynamic/absolute URL or multiple
  // candidates cannot identify a local receiver.
  function http(endpoint, method) {
    if (!/^\/[\w.-]+(?:\/[\w.-]+)*$/.test(endpoint) || !method) return
    const matches = []
    for (const sf of ctx.program.getSourceFiles()) {
      if (!local(sf) || sf.parseDiagnostics.length || !sf.fileName.match(/\/app\/.+\/route\.[jt]sx?$/)) continue
      if (!sf.fileName.replace(/\/route\.[jt]sx?$/, "").endsWith("/app" + endpoint)) continue
      for (const h of sf.statements) {
        if (ts.isFunctionDeclaration(h) && h.body && h.name?.text === method.toUpperCase() &&
            exported(h) && h.parameters.length) matches.push(h)
      }
    }
    if (matches.length !== 1) return
    const h = matches[0], reads = []
    walk(h.body, (n) => {
      if (ts.isFunctionLike(n)) return false
      if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) &&
          n.expression.name.text === "json" && path(n.expression.expression, h.parameters[0])?.parts.length === 0)
        reads.push(n)
    })
    return { h, root: reads.length === 1 ? reads[0] : null, prefix: [] }
  }

  function inspect(call, wire, frame) {
    const { transport, endpoint, packet, send } = wire
    let payload = packet, route = endpoint, target
    if (transport === "fetch") {
      if (call !== send && !call.arguments.some((arg) => source(arg) === packet)) return
      target = http(endpoint, wire.method)
    } else {
      const serverFn = server(endpoint)
      if (serverFn) target = { h: serverFn, root: serverFn.parameters[0], prefix: ["data"] }
      if (call !== send && !call.arguments.some((a) => source(a) === packet)) {
        const envelope = fields(packet)
        if (!envelope || envelope.size !== 2) return
        const entries = [...envelope].map(([k, v]) => [k, source(v, frame)])
        const tag = entries.find(([, v]) => literal(v) != null)
        const body = entries.find(([, v]) => v && call.arguments.some((a) => source(a) === v))
        if (!tag || !body || tag === body) return
        payload = body[1]
        route = literal(tag[1])
        target = serverFn && handler(serverFn, tag[0], route, body[0])
      }
    }
    const props = fields(payload)
    if (!props?.size || !(hit(call) || hit(payload))) return
    const constraints = [], uses = [], checked = new Set()
    const contextual = checker.getContextualType(payload)
    const types = contextual?.isUnion() ? contextual.types.filter((t) => {
      for (const [name, value] of props) {
        const actual = literal(source(value))
        if (actual == null) continue
        const expected = checker.getTypeOfPropertyOfType(t, name)
        if (expected?.isStringLiteral() && expected.value !== actual) return false
      }
      return true
    }) : [contextual]
    const conditions = guards(call, site)
    const request = [...props].map(([name, value]) => {
      for (const t of types) {
        for (const d of t?.getProperty(name)?.declarations || []) {
          if (inSnapshot(d)) constraints.push({ kind: "type", field: name, site: site(d), text: text(d) })
        }
      }
      return { name, site: site(value.parent), value: text(value),
        type: checker.typeToString(checker.getTypeAtLocation(value)).slice(0, 180), guards: conditions }
    })
    if (target?.root) {
      function fieldOf(a, exact = false) {
        const p = path(a, target.root)?.parts
        if (!p || (exact && p.length !== target.prefix.length + 1)) return
        if (target.prefix.every((x, i) => p[i] === x)) return p[target.prefix.length]
      }
      walk(target.h.body, (n) => {
        if (ts.isFunctionLike(n)) return false
        if (ts.isCaseClause(n)) {
          const field = fieldOf(n.parent.parent.expression)
          const sent = literal(source(props.get(field))), label = literal(expr(n.expression))
          if (sent != null && label != null && sent !== label) return false
        }
        // A request field used verbatim as the destination is a data flow,
        // independent of any conditions in this handler.
        if (ts.isCallExpression(n) && n.arguments.length && builtin(source(n.expression), "fetch")) {
          const field = fieldOf(n.arguments[0], true)
          if (props.has(field)) uses.push({ field, site: site(n.arguments[0]), kind: "fetch-target" })
        }
        const test = ts.isIfStatement(n) || ts.isSwitchStatement(n) ? n.expression :
          ts.isConditionalExpression(n) ? n.condition : null
        if (!test) return
        const found = new Set()
        walk(test, (a) => {
          if (ts.isFunctionLike(a)) return false
          if (!member(a) && !ts.isIdentifier(a)) return
          const field = fieldOf(a)
          if (props.has(field)) found.add(field)
        })
        for (const field of found) {
          checked.add(field)
          constraints.push({ kind: "guard", field, site: site(test), text: text(test) })
        }
      })
    }
    const parent = owner(call), escapes = []
    walk(parent?.body || call.getSourceFile(), (n) => {
      if (ts.isFunctionLike(n)) return false
      if (!member(n) || (member(n.parent) && n.parent.expression === n)) return
      const p = path(n, call)
      if (p?.cast) escapes.push({ site: site(n), expression: text(n), path: p.parts.join("."), cast: site(p.cast) })
    })
    const callee = source(call.expression)
    const wrapper = isConst(callee?.parent) ? callee.parent : fn(callee) ? callee : null
    return {
      id: key(call), site: site(call), owner: parent ? key(parent) : null, name: text(call.expression),
      transport, route, endpoint, wrapper: site(wrapper), receiver: site(target?.h),
      fields: request, constraints, uses, unchecked: [...props.keys()].filter((k) => !checked.has(k)), escapes,
    }
  }

  const rows = []
  for (const sf of ctx.changedSources.values()) {
    walk(sf, (n) => {
      if (!ts.isCallExpression(n) || !n.arguments.length || !n.arguments.some((a) => {
        const v = source(a)
        return v && ts.isObjectLiteralExpression(v) && (hit(n) || hit(v))
      })) return
      const frame = new Map(), wire = trace(n, frame)
      if (!wire?.packet) return
      const row = inspect(n, wire, frame)
      if (row) rows.push(row)
    })
  }
  return rows
}

module.exports = { scan }
