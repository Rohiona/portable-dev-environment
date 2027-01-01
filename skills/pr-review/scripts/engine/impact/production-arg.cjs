"use strict"

const ts = require("typescript")
const { expr, line, raw, walk } = require("./context.cjs")
const { isConst, pathBinding } = require("./decisions.cjs")
const { standard } = require("./guard-predicate.cjs")
const { resolve } = require("./assertions.cjs")
const excluded = /(^|\/)(__tests__|__mocks__|__fixtures__|tests?|test-support|fixtures?|testing|specs?|e2e|mocks?|stories)\/|(^|[/.])(tests?|spec|fake|stories|mock)\./i

// A literal key alone tells us nothing about the translator. Follow the
// callee's own binding and reject options that could override ns or keyPrefix.
function lookup(ctx, value, site) {
  const call = expr(value)
  if (!ts.isCallExpression(call) || ts.isOptionalChain(call) || call.arguments.length !== 1) return
  const callee = expr(call.expression), key = expr(call.arguments[0])
  if (!ts.isIdentifier(callee) || !ts.isStringLiteralLike(key) || !key.text || key.text.includes(":")) return
  const binding = pathBinding(local(ctx, callee))
  if (!binding || binding.parts.length !== 1 || binding.parts[0] !== "t" || !isConst(binding.d)) return
  const hook = expr(binding.d.initializer)
  if (!hook || !ts.isCallExpression(hook) || ts.isOptionalChain(hook) || hook.arguments.length !== 1) return
  const name = expr(hook.expression), ns = expr(hook.arguments[0])
  if (!ts.isIdentifier(name) || !ts.isStringLiteralLike(ns) || !ns.text) return
  const result = { key: key.text, namespace: ns.text }
  const pkg = imported(ctx, name, "useTranslation")
  if (pkg === "react-i18next" || pkg === "next-i18next" || pkg === null) return result
  const source = localHook(ctx, name, ns.text, site)
  if (source) return { ...result, ...source }
}

// null denotes the unbound global spelling, undefined an unrelated binding.
function imported(ctx, id, name) {
  if (!ts.isIdentifier(id)) return
  const symbol = ctx.checker.getSymbolAtLocation(id)
  if (!symbol && id.text === name) return null
  const d = ctx.single(symbol)
  if (d && ts.isImportSpecifier(d) && !d.isTypeOnly && !d.parent.parent.isTypeOnly &&
      (d.propertyName || d.name).text === name) return d.parent.parent.parent.moduleSpecifier.text
}

function symbolAt(ctx, id) {
  return ts.isShorthandPropertyAssignment(id.parent)
    ? ctx.checker.getShorthandAssignmentValueSymbol(id.parent) : ctx.checker.getSymbolAtLocation(id)
}

function local(ctx, id) {
  if (!id || !ts.isIdentifier(id)) return
  const s = symbolAt(ctx, id)
  if (s?.flags & ts.SymbolFlags.Alias && ctx.checker.getTypeOnlyAliasDeclaration(s)) return
  const d = ctx.declaration(id)
  if (ctx.local(d) && !d.getSourceFile().parseDiagnostics.length && !excluded.test(ctx.file(d))) return d
}

// Follow immutable references across named imports. The snapshot's checker
// deliberately does not read JSON, so retain the original default import.
function catalogs(ctx, root, namespace, site) {
  function object(n) {
    n = expr(n)
    const d = local(ctx, n)
    return fields(isConst(d) ? expr(d.initializer) : n)
  }
  const rows = []
  for (const [language, entry] of object(root) || []) {
    const id = expr(object(entry)?.get(namespace))
    if (!id || !ts.isIdentifier(id)) continue
    const d = ctx.single(symbolAt(ctx, id))
    if (!d || d.isTypeOnly) continue
    const clause = ts.isImportSpecifier(d) && d.propertyName?.text === "default" ? d.parent.parent : d
    if (!ts.isImportClause(clause) || clause.isTypeOnly) continue
    const from = clause.parent.moduleSpecifier.text
    if (from?.endsWith(".json")) rows.push({ language, from, site: site(clause.parent) })
  }
  return rows
}

const direct = (n) => n && ts.isCallExpression(n) && !ts.isOptionalChain(n)
const synchronous = (fn) => !fn.asteriskToken && !fn.modifiers?.some((m) => m.kind === ts.SyntaxKind.AsyncKeyword)
const refers = (ctx, node, d) => !!node && ts.isIdentifier(expr(node)) && ctx.declaration(expr(node)) === d

function defaultNamespace(ctx, value, parameter) {
  const same = (n) => refers(ctx, n, parameter)
  if (same(value)) return true
  if (!value || !ts.isConditionalExpression(value) || !same(value.whenFalse)) return false
  const test = expr(value.condition), first = expr(value.whenTrue)
  if (!direct(test) || test.arguments.length !== 1 || !same(test.arguments[0])) return false
  const check = expr(test.expression)
  return ts.isPropertyAccessExpression(check) && ts.isIdentifier(check.expression) &&
    check.expression.text === "Array" && check.name.text === "isArray" && standard(ctx, check.expression) &&
    standard(ctx, check.name) && ts.isElementAccessExpression(first) && same(first.expression) &&
    ts.isNumericLiteral(first.argumentExpression) && first.argumentExpression.text === "0"
}

// Trace the returned t back through the memoized instance and its factory.
// Unrelated hooks that happen to use the same names do not establish a link.
function localHook(ctx, name, namespace, site) {
  const d = local(ctx, name)
  const fn = isConst(d) ? expr(d.initializer) : d
  if (!fn?.body || !ts.isFunctionLike(fn) || !synchronous(fn) || !ts.isBlock(fn.body) || fn.parameters.length !== 1) return
  const param = fn.parameters[0], statements = fn.body.statements, last = statements.at(-1)
  if (!ts.isIdentifier(param.name) || param.dotDotDotToken || !last || !ts.isReturnStatement(last) ||
      !statements.slice(0, -1).every(ts.isVariableStatement)) return
  const t = expr(fields(expr(last.expression))?.get("t"))
  if (!t || !ts.isPropertyAccessExpression(t) || ts.isOptionalChain(t) || t.name.text !== "t") return
  const instance = local(ctx, expr(t.expression))
  if (!isConst(instance) || instance.parent.parent.parent !== fn.body) return
  const memo = expr(instance.initializer)
  if (!direct(memo) || !memo.arguments.length || !["react", null].includes(imported(ctx, memo.expression, "useMemo"))) return
  const callback = expr(memo.arguments[0])
  if (!(ts.isArrowFunction(callback) || ts.isFunctionExpression(callback)) || !synchronous(callback) ||
      !ts.isBlock(callback.body) || callback.body.statements.length !== 3) return
  const [create, init, ret] = callback.body.statements
  if (!ts.isVariableStatement(create) || create.declarationList.declarations.length !== 1 ||
      !ts.isExpressionStatement(init) || !ts.isReturnStatement(ret)) return
  const i = create.declarationList.declarations[0], call = expr(i.initializer)
  const start = expr(ts.isVoidExpression(init.expression) ? init.expression.expression : init.expression)
  if (!isConst(i) || !refers(ctx, ret.expression, i) || !direct(start) || start.arguments.length ||
      !ts.isPropertyAccessExpression(start.expression) || start.expression.name.text !== "init" ||
      !refers(ctx, start.expression.expression, i)) return
  if (!direct(call) || call.arguments.length !== 1 || imported(ctx, call.expression, "createInstance") !== "i18next") return
  const options = fields(expr(call.arguments[0]))
  if (!options || !refers(ctx, options.get("ns"), param) ||
      !defaultNamespace(ctx, expr(options.get("defaultNS")), param) || options.has("keySeparator") ||
      options.has("nsSeparator")) return
  const rows = catalogs(ctx, options.get("resources"), namespace, site)
  if (rows.length) return { hook: site(d), catalogs: rows }
}

function fields(object) {
  if (!object || !ts.isObjectLiteralExpression(object)) return
  const values = new Map()
  for (const p of object.properties) {
    if (!ts.isPropertyAssignment(p) && !(ts.isShorthandPropertyAssignment(p) && !p.objectAssignmentInitializer)) return
    if (ts.isComputedPropertyName(p.name) || p.name.text === "__proto__" || values.has(p.name.text)) return
    values.set(p.name.text, ts.isPropertyAssignment(p) ? p.initializer : p.name)
  }
  return values
}

function collect(ctx, requests) {
  const rows = requests.map(() => [])
  if (!requests.length) return rows
  const targets = new Map()
  requests.forEach(({ fn, index, field }, i) => {
    if (!targets.has(fn)) targets.set(fn, [])
    targets.get(fn).push({ index, field, out: rows[i] })
  })
  const site = (n) => ({ file: ctx.file(n), line: line(n), end: line(n, true), start: n.getStart() })
  function inspect(n) {
    if (!ts.isCallExpression(n) || ts.isOptionalChain(n) || n.arguments.some(ts.isSpreadElement) ||
        !n.arguments.some((arg) => ts.isObjectLiteralExpression(expr(arg)))) return
    const wanted = targets.get(resolve(ctx, targets, n.expression))
    if (!wanted) return
    const args = new Map()
    for (const { index, field, out } of wanted) {
      const object = expr(n.arguments[index])
      if (!object || !ts.isObjectLiteralExpression(object)) continue
      if (!args.has(index)) args.set(index, fields(object))
      const value = args.get(index)?.get(field)
      if (!value) continue
      const code = raw(value)
      const row = { call: site(n), site: site(value), expression: code.length > 180 ? code.slice(0, 179) + "…" : code }
      const translation = lookup(ctx, value, site)
      if (translation) row.lookup = translation
      out.push(row)
    }
  }
  for (const sf of ctx.program.getSourceFiles()) {
    if (ctx.local(sf) && !sf.parseDiagnostics.length && !excluded.test(ctx.file(sf))) walk(sf, inspect)
  }
  return rows
}

module.exports = { collect }
