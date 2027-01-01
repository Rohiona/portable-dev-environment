"use strict"

const ts = require("typescript")
const { expr, line, walk, raw } = require("./context.cjs")
const { isConst } = require("./decisions.cjs")
const { analyze, standard } = require("./guard-predicate.cjs")
const K = ts.SyntaxKind
const excluded = /(^|\/)(__tests__|tests?|e2e|__mocks__|mocks?|fixtures|__fixtures__)\/|(^|[./])(spec|test|stories|mock)\./

function properties(n) {
  if (!n || !ts.isObjectLiteralExpression(n)) return
  const fields = new Map()
  for (const p of n.properties) {
    if (!ts.isPropertyAssignment(p) && !ts.isShorthandPropertyAssignment(p)) return
    if (!ts.isIdentifier(p.name) && !ts.isStringLiteralLike(p.name)) return
    const k = p.name.text
    if (!k || fields.has(k) || k === "__proto__") return
    fields.set(k, ts.isPropertyAssignment(p) ? expr(p.initializer) : p.name)
  }
  return fields
}

function compare(stages) {
  const bounds = [...new Set(stages.flatMap((s) => s.bounds))].sort((a, b) => a - b)
  const values = new Set([null, -1, 0, 0.5, 1])
  for (const [i, n] of bounds.entries()) {
    for (const x of [n, n - 1, n + 1, n - 0.5, n + 0.5]) if (Number.isFinite(x)) values.add(x)
    if (i) values.add(bounds[i - 1] / 2 + n / 2)
  }
  if (values.size > 128) return
  const tests = [...values].map((input) => ({ input, allowed: stages.map((s) => s.decide?.(input) ?? null) }))
  const incomplete = stages.some((s) => !s.decide)
  const differs = tests.some(({ allowed }) => allowed.includes(true) && allowed.includes(false))
  const status = incomplete ? "未確認" : differs ? "条件差あり" : "調べた値で差なし"
  return { tests, incomplete, status, stages: stages.map((s) => s.detail) }
}

// A static URL and HTTP method identify a candidate route, not a deployed service.
// Compare only guards on the same untransformed value at all three entry points.
function scan(ctx) {
  const items = [], gaps = [], routes = new Map()
  const files = ctx.program.getSourceFiles().filter((f) =>
    ctx.local(f) && !f.parseDiagnostics.length && !excluded.test(ctx.file(f)))
  const eligible = new Set(files)
  const loc = (n) => ctx.file(n) + ":" + line(n)
  const direct = (c) => c && ts.isCallExpression(c) && !ts.isOptionalChain(c) && c.arguments.length === 1
  function resolve(c) {
    if (!direct(c) || !ts.isIdentifier(c.expression)) return
    const symbol = ctx.checker.getSymbolAtLocation(c.expression)
    if ((symbol?.flags & ts.SymbolFlags.Alias) && ctx.checker.getTypeOnlyAliasDeclaration(symbol)) return
    const d = ctx.declaration(c.expression)
    const fn = isConst(d) ? expr(d.initializer) : d
    if (!fn?.body || !ts.isFunctionLike(fn) || !eligible.has(fn.getSourceFile()) ||
        fn !== ctx.checker.getResolvedSignature(c)?.declaration || fn.asteriskToken ||
        fn.modifiers?.some((m) => m.kind === K.AsyncKeyword || ts.isDecorator(m))) return
    const p = fn.parameters[0]
    if (fn.parameters.length === 1 && ts.isIdentifier(p.name) && !p.initializer && !p.dotDotDotToken) return fn
  }
  function same(node, d, field) {
    let n = expr(node)
    if (field !== null) {
      if (!ts.isPropertyAccessExpression(n) || n.questionDotToken || n.name.text !== field) return false
      n = expr(n.expression)
    }
    return ts.isIdentifier(n) && ctx.declaration(n) === d
  }

  function stage(stmts, d, field, site) {
    const guards = [], predicates = []
    const detail = { at: loc(site), guards, notes: [], status: "未確認" }
    const result = { detail, changed: false, numeric: false, bounds: [] }
    for (const st of stmts) {
      if (ts.isEmptyStatement(st)) continue
      if (!ts.isIfStatement(st) || st.elseStatement) return
      const then = st.thenStatement
      const list = ts.isBlock(then) ? then.statements : [then]
      if (list.length !== 1 || !(ts.isReturnStatement(list[0]) || ts.isThrowStatement(list[0]))) return
      const test = expr(st.expression)
      if (!ts.isPrefixUnaryExpression(test) || test.operator !== K.ExclamationToken) return
      const call = expr(test.operand)
      if (!direct(call) || !same(call.arguments[0], d, field)) return
      const fn = resolve(call)
      if (!fn) {
        detail.notes.push("検査関数の実装を特定できません。")
        continue
      }
      const pred = analyze(ctx, fn)
      guards.push({ at: loc(st), definition: loc(fn), code: raw(fn).slice(0, 280) })
      result.changed ||= ctx.hit(fn)
      result.numeric ||= pred.numeric
      result.bounds.push(...pred.bounds)
      detail.notes.push(...pred.notes)
      predicates.push(pred)
    }
    if (!guards.length && !detail.notes.length) detail.notes.push("対象の項目の検査を特定できません。")
    if (!detail.notes.length) {
      detail.status = "条件を抽出"
      result.decide = (x) => predicates.every((p) => p.decide(x))
    }
    return result
  }

  function receiver(fn, key) {
    const p = fn.parameters[0]
    if (!p || !ts.isIdentifier(p.name) || !ts.isBlock(fn.body)) return
    const stmts = fn.body.statements, start = stmts[0], last = stmts.at(-1)
    if (!start || !ts.isVariableStatement(start) || start.declarationList.declarations.length !== 1) return
    const d = start.declarationList.declarations[0], init = expr(d.initializer)
    if (!isConst(d) || !ts.isIdentifier(d.name) || !init || !ts.isAwaitExpression(init)) return
    const read = expr(init.expression)
    if (!ts.isCallExpression(read) || ts.isOptionalChain(read) || read.arguments.length ||
        !ts.isPropertyAccessExpression(read.expression) || read.expression.name.text !== "json" ||
        !standard(ctx, read.expression.name) || !same(read.expression.expression, p, null)) return
    const c = ts.isReturnStatement(last) && expr(last.expression)
    const next = resolve(c)
    if (!next || !same(c.arguments[0], d, key) || !ts.isBlock(next.body)) return
    const body = next.body.statements, end = body.at(-1), input = next.parameters[0]
    if (!end || !ts.isReturnStatement(end) || !end.expression || !same(end.expression, input, null)) return
    const middle = stage(stmts.slice(1, -1), d, key, c)
    const final = stage(body.slice(0, -1), input, null, end)
    if (middle && final) return { next, middle, final }
  }

  for (const file of files) {
    const route = ctx.file(file).match(/^((?:[^/]+\/)*?)app\/([\w.-]+(?:\/[\w.-]+)*)\/route\.[jt]sx?$/)
    if (!route) continue
    for (const s of file.statements) {
      if (!ts.isFunctionDeclaration(s) || !s.body || !s.name ||
          !s.modifiers?.some((m) => m.kind === K.ExportKeyword) ||
          s.modifiers.some((m) => m.kind === K.DefaultKeyword) || !/^(POST|PUT|PATCH|DELETE)$/.test(s.name.text)) continue
      const pair = s.name.text + " /" + route[2]
      if (!routes.has(pair)) routes.set(pair, [])
      routes.get(pair).push({ fn: s, prefix: route[1].replace(/(^|\/)src\/$/, "$1") })
    }
  }
  for (const file of files) {
    if (!routes.size || !file.text.includes("fetch")) continue
    walk(file, (c) => {
      if (!ts.isCallExpression(c) || ts.isOptionalChain(c) || !ts.isIdentifier(c.expression) ||
          c.expression.text !== "fetch" || c.arguments.length !== 2 || !standard(ctx, c.expression)) return
      const [url, opts] = c.arguments, options = properties(expr(opts))
      const method = options?.get("method"), body = options?.get("body")
      if (!ts.isStringLiteralLike(url) || !method || !ts.isStringLiteralLike(method)) return
      const pair = method.text.toUpperCase() + " " + url.text
      const matches = routes.get(pair)?.filter((r) => ctx.file(file).startsWith(r.prefix))
      if (matches?.length !== 1 || !direct(body) || !ts.isPropertyAccessExpression(body.expression)) return
      const { expression: json, name } = body.expression
      if (name.text !== "stringify" || !ts.isIdentifier(json) || json.text !== "JSON" ||
          !standard(ctx, json) || !standard(ctx, name)) return
      const fields = properties(expr(body.arguments[0])), handler = matches[0].fn
      const fn = ts.findAncestor(c, ts.isFunctionLike)
      if (!fields || fields.has("toJSON") || !fn?.body || !ts.isBlock(fn.body) || fn.asteriskToken) return
      if ([...fields.values()].some((v) => !ts.isIdentifier(v) && !ts.isLiteralExpression(v) &&
          ![K.TrueKeyword, K.FalseKeyword, K.NullKeyword].includes(v.kind))) return
      const statements = fn.body.statements, last = statements.at(-1)
      if (!last || !ts.isReturnStatement(last) || expr(last.expression) !== c) return
      for (const [field, val] of fields) {
        if (!ts.isIdentifier(val)) continue
        const source = ctx.declaration(val)
        if (!fn.parameters.includes(source) || !ts.isIdentifier(source.name) || source.dotDotDotToken) continue
        const link = receiver(handler, field)
        if (!link) continue
        const first = stage(statements.slice(0, -1), source, null, c)
        if (!first) continue
        const stages = [first, link.middle, link.final]
        if (!stages.some((s) => s.numeric) ||
            !([fn, handler, link.next].some(ctx.hit) || stages.some((s) => s.changed))) continue
        const comparison = compare(stages)
        if (comparison) items.push({ pair, field, from: loc(c), to: loc(handler), ...comparison })
        else gaps.push({ at: loc(c), reason: "比較する境界値が上限を超えました。" })
      }
    })
  }
  return { items, gaps }
}

module.exports = { scan }
