"use strict"

const ts = require("typescript")
const { expr, line, raw, walk } = require("./context.cjs")
const { isConst, member, property } = require("./decisions.cjs")
const K = ts.SyntaxKind
const { testFile } = require("./contract-ports.cjs")
const testNames = /^(?:it|fit|xit|test|xtest|describe|fdescribe|xdescribe|suite)$/
const modifiers = /^(?:skip|only|todo|concurrent|sequential|failing|fails|each|skipIf|runIf|for)$/
const mocks = /^(?:mock|doMock|setMock|spyOn|unstable_mockModule|enableAutomock|replaceProperty)$/

// The snapshot does not contain runner packages. Inspect the *local* symbol
// before following aliases to distinguish runner imports, globals and shadows.
function runner(ctx, n) {
  const member = ts.isPropertyAccessExpression(n)
  const id = member ? expr(n.expression) : n
  if (!ts.isIdentifier(id)) return
  const symbol = ctx.checker.getSymbolAtLocation(id)
  if (!symbol) return member ? undefined : id.text
  const d = ctx.single(symbol)
  if (!d || !(member ? ts.isNamespaceImport(d) : ts.isImportSpecifier(d)) || d.isTypeOnly) return
  const clause = member ? d.parent : d.parent.parent
  if (clause.isTypeOnly) return
  const name = member ? n.name.text : (d.propertyName || d.name).text
  const pkg = clause.parent.moduleSpecifier.text
  if (pkg === "@jest/globals" || pkg === "vitest" || (name === "render" && pkg?.startsWith("@testing-library/")))
    return name
}

function registration(ctx, call) {
  let n = expr(call.expression)
  if (ts.isTaggedTemplateExpression(n) && ts.isPropertyAccessExpression(n.tag) && n.tag.name.text === "each")
    n = n.tag
  if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) &&
      /^(each|skipIf|runIf|for)$/.test(n.expression.name.text)) n = n.expression
  const flags = []
  while (ts.isPropertyAccessExpression(n) && modifiers.test(n.name.text)) {
    flags.push(n.name.text)
    n = expr(n.expression)
  }
  const name = runner(ctx, n)
  if (!testNames.test(name)) return
  return {
    suite: /describe|suite/.test(name),
    only: name.startsWith("f") || flags.includes("only"),
    skipped: name.startsWith("x") || flags.includes("skip") || flags.includes("todo"),
    simple: !ts.isOptionalChain(call) && flags.every((s) => s === "only" || s === "concurrent" || s === "sequential"),
  }
}

// Only unconditional, top-level expressions. A previous early exit or complex
// control flow ends the prefix. Keep the preceding const for one-hop observations.
function statements(body) {
  const roots = new Map()
  if (!body.statements) return roots.set(expr(body), null)
  let prior = null
  for (const s of body.statements) {
    if (ts.isVariableStatement(s)) {
      const ds = s.declarationList.declarations
      prior = ds.length === 1 && isConst(ds[0]) && ts.isIdentifier(ds[0].name) ? ds[0] : null
      continue
    }
    if (ts.isExpressionStatement(s) || ts.isReturnStatement(s)) roots.set(expr(s.expression), prior)
    prior = null
    if (ts.isReturnStatement(s) || ts.isThrowStatement(s) || ts.isIfStatement(s) || ts.isBlock(s) || ts.isLabeledStatement(s) ||
        ts.isSwitchStatement(s) || ts.isTryStatement(s) || ts.isIterationStatement(s, false)) break
  }
  return roots
}

function concrete(ctx, node) {
  const n = expr(node)
  if (ts.isStringLiteralLike(n) || ts.isNumericLiteral(n) || [K.TrueKeyword, K.FalseKeyword, K.NullKeyword].includes(n.kind))
    return true
  if (ts.isIdentifier(n)) return n.text === "undefined" && !ctx.declaration(n)
  if (ts.isPrefixUnaryExpression(n)) return n.operator === K.MinusToken && ts.isNumericLiteral(n.operand)
  if (ts.isArrayLiteralExpression(n)) return n.elements.every((e) => concrete(ctx, e))
  if (ts.isObjectLiteralExpression(n)) return n.properties.every((p) =>
    ts.isPropertyAssignment(p) && !ts.isComputedPropertyName(p.name) && p.name.text !== "__proto__" && concrete(ctx, p.initializer))
  return false
}

// Resolve against the original function node, including re-exports, namespace
// imports and immutable aliases. Never infer the target from its spelling.
function resolve(ctx, targets, node) {
  const matches = (n) => targets ? targets.has(n) :
    ts.isFunctionLike(n) && !!n.body && ctx.local(n) && !testFile(ctx.file(n))
  const seen = new Set()
  let n = expr(node)
  while (n && !seen.has(n)) {
    if (matches(n)) return n
    seen.add(n)
    if (ts.isPropertyAccessExpression(n)) {
      const d = ctx.single(ctx.checker.getSymbolAtLocation(n.expression))
      if (!d || !ts.isNamespaceImport(d) || d.parent.isTypeOnly) return
      n = n.name
    }
    if (!ts.isIdentifier(n)) return
    const symbol = ctx.checker.getSymbolAtLocation(n)
    if ((symbol?.flags & ts.SymbolFlags.Alias) && ctx.checker.getTypeOnlyAliasDeclaration(symbol)) return
    const d = ctx.declaration(n)
    if (!ctx.local(d) || d.getSourceFile().parseDiagnostics.length) return
    if (matches(d)) return d
    if (!isConst(d)) return
    n = expr(d.initializer)
  }
}

function scan(ctx, targets, register, rows = []) {
  const result = { tests: [], calls: [], assertions: [], limitations: [] }
  const selected = new Set(targets), gaps = new Set()
  const pending = [], fixtures = []
  if (!selected.size && !register) return result
  const id = (n) => ctx.file(n) + "@" + n.getStart()
  const site = (n) => ({ file: ctx.file(n), line: line(n), end: line(n, true), start: n.getStart() })

  // Discover targets before looking up their other callers. A changed test can
  // be the only seed, and its file may be last in the TypeScript program.
  const seeds = new Map()
  const moduleSource = require("./test-module.cjs").create(ctx, runner)
  const loaded = new Map()
  function resolveCall(name, candidates) {
    const fn = resolve(ctx, candidates, name)
    if (fn) return fn
    if (!loaded.has(name)) loaded.set(name, moduleSource(name))
    const origin = loaded.get(name)
    if (origin && (!candidates || candidates.has(origin.fn))) return origin.fn
  }
  // Join by AST span, not by line number or text: several tests or calls
  // can share the same line. Transfers already have their stable positions.
  const span = (file, start, end) => JSON.stringify([file, start, end])
  const transfers = new Map()
  for (const row of rows) {
    if (row.kind !== "argument" || row.side !== ctx.side) continue
    transfers.set(span(row.file, row.start, row.end), row.position)
  }
  function positions(...nodes) {
    return Array.from(new Set(nodes.filter(Boolean).map((n) =>
      transfers.get(span(ctx.file(n), n.getStart(), n.getEnd()))).filter(Number.isSafeInteger)))
  }
  function seed(n, cause, kind) {
    const name = ts.isCallExpression(n) ? n.expression : n.tagName
    const fn = resolveCall(name, null)
    if (!fn || !register(fn)) return
    selected.add(fn)
    if (!seeds.has(n) || kind === "expect") seeds.set(n, { kind, site:site(cause) })
  }
  function discover(body) {
    walk(body, (n) => {
      if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
        if (ctx.hit(n)) seed(n, n, "render")
        return
      }
      if (!ts.isCallExpression(n)) return
      if (ctx.hit(n)) seed(n, n, "call")
      else {
        for (const arg of n.arguments) {
          const v = expr(arg)
          const d = ts.isIdentifier(v) && ctx.declaration(v)
          if (d && isConst(d) && ctx.local(d) && testFile(ctx.file(d)) && ctx.hit(d)) {
            seed(n, d, "input")
            break
          }
        }
      }
      if (!ts.isPropertyAccessExpression(n.expression) || !ctx.hit(n)) return
      let test = expr(n.expression.expression)
      if (ts.isPropertyAccessExpression(test) && test.name.text === "not") test = expr(test.expression)
      if (!ts.isCallExpression(test) || runner(ctx, expr(test.expression)) !== "expect" ||
          test.arguments.length !== 1) return
      let value = expr(test.arguments[0])
      if (ts.isIdentifier(value)) {
        const d = ctx.declaration(value)
        if (isConst(d)) value = expr(d.initializer)
      }
      if (value && ts.isCallExpression(value)) seed(value, n, "expect")
    })
  }

  function inspect(test, body, simple) {
    const calls = new Map(), matchers = []
    walk(body, (n) => {
      const call = ts.isCallExpression(n)
      const jsx = ts.isJsxSelfClosingElement(n) || ts.isJsxOpeningElement(n)
      if (!call && !jsx) return
      if (call && ts.isPropertyAccessExpression(n.expression)) matchers.push(n)
      const name = call ? n.expression : n.tagName
      const target = call ? resolveCall(name, selected) : resolve(ctx, selected, name)
      if (!target) return
      if (jsx) {
        let parent = n
        while (parent !== body && !ts.isCallExpression(parent)) parent = parent.parent
        if (!ts.isCallExpression(parent) || runner(ctx, expr(parent.expression)) !== "render") return
      }
      const inputs = Array.from(call ? n.arguments : n.attributes.properties, raw)
      const record = { id: id(n), target: id(target), test: test.id, site: site(n), inputs, kind: call ? "call" : "render" }
      if (loaded.get(name)?.fn === target) record.modulePath = loaded.get(name).via
      if (seeds.has(n)) {
        record.seed = seeds.get(n)
        record.transfers = call ? positions(n,...n.arguments) : []
      }
      calls.set(n, record)
    })
    if (!calls.size) return
    result.tests.push(test)
    for (const call of calls.values()) result.calls.push(call)
    const roots = statements(body)
    for (const n of matchers) {
      const matcher = n.expression.name.text
      let subject = expr(n.expression.expression)
      const negated = ts.isPropertyAccessExpression(subject) && subject.name.text === "not"
      if (negated) subject = expr(subject.expression)
      if (!ts.isCallExpression(subject) || runner(ctx, expr(subject.expression)) !== "expect" ||
          subject.arguments.length !== 1) continue
      let value = expr(subject.arguments[0]), binding = null
      if (ts.isIdentifier(value)) {
        binding = ctx.declaration(value)
        if (!isConst(binding) || !ts.isIdentifier(binding.name)) continue
        value = expr(binding.initializer)
      }
      const call = calls.get(value)
      if (!call) {
        const link = require("./derived-test.cjs").observation(ctx, subject.arguments[0], calls, site)
        if (link) {
          link.call.derived ??= []
          link.call.derived.push({site:site(n), matcher, negated, expression:link.expression, via:link.via})
        }
        continue
      }
      if (call.kind !== "call") continue
      const args = n.arguments
      const fixed = matcher === "toBeNull" ? "null" : matcher === "toBeUndefined" ? "undefined" : null
      const exact = fixed != null ? args.length === 0 :
        /^(toBe|toEqual|toStrictEqual)$/.test(matcher) && args.length === 1 && concrete(ctx, args[0])
      const expected = fixed ?? args.map(raw).join(", ")
      const linked = !call.modulePath && simple && !test.skipped && !negated && exact && roots.has(n) &&
        (!binding || binding === roots.get(n)) && ![value, subject, n].some(ts.isOptionalChain)
      const direct = linked && value.arguments.every((arg) => concrete(ctx, arg))
      const assertion = { id: id(n), call: call.id, site: site(n), matcher, expected, negated, direct }
      if (call.seed) {
        assertion.linked = linked
        assertion.changed = ctx.hit(n)
        assertion.transfers = positions(...args)
        if (!linked) {
          assertion.reason = test.skipped ? "除外指定" : call.modulePath ? "動的な読込経路のみ" : !simple ? "テスト構成またはモックが未解決" :
            negated ? "否定形" : !exact ? "期待値が未確定" : "実行経路が未確定"
        }
        if (linked && args.length === 1 && ts.isStringLiteralLike(expr(args[0]))) {
          const fn = resolve(ctx, selected, value.expression)
          const field = require("./fixture-return.cjs").trace(ctx, fn, value, expr(args[0]))
          if (field) fixtures.push({fn, assertion, field})
        }
      }
      result.assertions.push(assertion)
    }
  }

  for (const file of ctx.program.getSourceFiles()) {
    if (!ctx.local(file) || !testFile(ctx.file(file))) continue
    if (file.parseDiagnostics.length) {
      gaps.add("構文を解釈できないテストファイルがあります。")
      continue
    }
    const cases = []
    let focused = false, mocked = false
    function checkMock(n) {
      if (mocked || !ts.isCallExpression(n)) return
      const e = expr(n.expression)
      if (member(e) && mocks.test(property(e)) && /^(jest|vi)$/.test(runner(ctx, expr(e.expression)))) mocked = true
    }
    // Collect the whole file first. A later .only or a hoisted mock can change
    // the interpretation of earlier calls, even in an unrelated test case.
    function collect(body, scope) {
      const roots = statements(body)
      walk(body, (n) => {
        if (!ts.isCallExpression(n)) return
        checkMock(n)
        const reg = registration(ctx, n)
        if (!reg) return
        const callback = expr(n.arguments[1])
        focused ||= reg.only
        if (!callback || !(ts.isArrowFunction(callback) || ts.isFunctionExpression(callback))) return
        const next = {
          only: scope.only || reg.only,
          skipped: scope.skipped || reg.skipped,
          simple: scope.simple && reg.simple && roots.has(n) && !callback.asteriskToken,
        }
        if (reg.suite) collect(callback.body, next)
        else {
          const first = n.arguments[0]
          const title = ts.isStringLiteralLike(first) ? first.text : raw(first)
          cases.push({ ...next, node: n, body: callback.body, title })
          if (!mocked) walk(callback.body, checkMock)
        }
        return false
      })
    }
    collect(file, { only: false, skipped: false, simple: true })
    if (register && ctx.changedSources.has(ctx.file(file)))
      for (const item of cases) discover(item.body)
    pending.push({ cases, focused, mocked })
  }
  for (const { cases, focused, mocked } of pending) {
    const count = result.tests.length
    for (const { node, title, body, only, skipped, simple } of cases) {
      const test = { id: id(node), site: site(node), title, skipped: skipped || (focused && !only) }
      inspect(test, body, simple && !mocked)
    }
    if (mocked && result.tests.length > count)
      gaps.add("モック指定のあるファイルでは実装の呼び出しを確定していません。")
  }
  if (fixtures.length) {
    const requests = fixtures.map(({fn, field}) => ({fn, index:field.index, field:field.field}))
    const production = require("./production-arg.cjs").collect(ctx, requests)
    require("./fixture-catalog.cjs").locate(ctx.program.getCurrentDirectory(), production.flat(), gaps)
    fixtures.forEach(({assertion,field}, i) => {
      assertion.fixture = {...field, production:production[i]}
    })
  }
  result.limitations = [...gaps]
  return result
}

module.exports = { scan, resolve }
