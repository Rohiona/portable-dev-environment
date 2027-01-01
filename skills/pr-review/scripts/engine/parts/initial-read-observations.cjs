"use strict"

// Pair a fallback in the first render with a second read feeding the same
// state. No component code runs here. Whether the source is ready is a question.
const { ts } = require("../ast-try/lib.cjs")
const { reactHook } = require("./observation-refs.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const unwrap = (n) => n && ts.skipOuterExpressions(n)
const callback = (n) => n && (ts.isArrowFunction(n) || ts.isFunctionExpression(n))
const owner = (n) => ts.findAncestor(n.parent, ts.isFunctionLike)

function localValue(checker, name, scopes) {
  const d = checker.getSymbolAtLocation(name)?.valueDeclaration
  if (d && ts.isVariableDeclaration(d) && (d.parent.flags & ts.NodeFlags.Const) && scopes.has(owner(d)))
    return unwrap(d.initializer)
}

// Limit the chain to local const aliases, a zero-argument getter or a ref,
// and static properties. A value captured outside the effect is not a re-read.
function source(checker, expr, scopes, depth = 0) {
  const n = unwrap(expr)
  if (!n || depth >= 16) return
  const trace = (x) => source(checker, x, scopes, depth + 1)
  if (ts.isIdentifier(n)) return trace(localValue(checker, n, scopes))
  if (ts.isCallExpression(n) && !n.arguments.length && ts.isIdentifier(n.expression)) {
    const key = checker.getSymbolAtLocation(n.expression)
    if (key) return { key, path: "()", read: n, fallback: !!n.questionDotToken }
  }
  if (ts.isPropertyAccessExpression(n)) {
    if (ts.isIdentifier(n.expression) && n.name.text === "current") {
      const key = checker.getSymbolAtLocation(n.expression)
      if (key) return { key, path: ".current", read: n, fallback: !!n.questionDotToken }
    }
    const v = trace(n.expression)
    if (v) return { ...v, path: v.path + "." + n.name.text, fallback: v.fallback || !!n.questionDotToken }
  }
  if (ts.isBinaryExpression(n) && ["??", "||"].includes(n.operatorToken.getText())) {
    const v = trace(n.left)
    if (v) return { ...v, fallback: true }
  }
  if (ts.isConditionalExpression(n)) {
    let guard = unwrap(n.condition), branch = n.whenTrue
    if (ts.isBinaryExpression(guard)) {
      const op = guard.operatorToken.getText()
      const missing = (x) => x.kind === ts.SyntaxKind.NullKeyword ||
        (ts.isIdentifier(x) && x.text === "undefined" && !checker.getSymbolAtLocation(x)?.declarations?.length)
      if (!["==", "===", "!=", "!=="].includes(op)) return
      if (op.startsWith("=")) branch = n.whenFalse
      guard = missing(guard.right) ? guard.left : missing(guard.left) ? guard.right : undefined
    }
    const test = trace(guard)
    if (!test) return
    const v = trace(branch)
    if (v && v.key === test.key && (v.path === test.path || v.path.startsWith(test.path + ".")))
      return { ...v, fallback: true }
  }
}

function stateRead(checker, call) {
  const decl = call.parent
  if (!ts.isVariableDeclaration(decl) || !ts.isArrayBindingPattern(decl.name) ||
      !(decl.parent.flags & ts.NodeFlags.Const)) return
  const setter = decl.name.elements[1]?.name
  if (!setter || !ts.isIdentifier(setter)) return
  let expr = unwrap(call.arguments[0])
  const scopes = new Set()
  if (callback(expr)) {
    scopes.add(expr)
    expr = expr.body
    if (ts.isBlock(expr)) {
      const returns = expr.statements.filter(ts.isReturnStatement)
      if (returns.length !== 1) return
      expr = returns[0].expression
    }
  }
  const v = source(checker, expr, scopes)
  const symbol = checker.getSymbolAtLocation(setter)
  if (v?.fallback && symbol) return { symbol, v, call }
}

function updates(checker, effect, states, emit) {
  const scopes = new Set([effect])
  // Only follow a local helper that is actually called inside the effect.
  // A cleanup or a listener alone does not establish a second read on mount.
  function visit(n, via) {
    if (!states.size || ts.isFunctionLike(n) || ts.isClassLike(n)) return
    if (ts.isCallExpression(n) && ts.isIdentifier(n.expression)) {
      const first = states.get(checker.getSymbolAtLocation(n.expression))
      if (first) {
        const v = source(checker, n.arguments[0], scopes)
        if (v && v.key === first.v.key && v.path === first.v.path) emit(first, v.read, n, via)
      } else if (!via && !n.arguments.length) {
        const fn = localValue(checker, n.expression, scopes)
        if (callback(fn)) {
          scopes.add(fn)
          visit(fn.body, n)
          scopes.delete(fn)
        }
      }
    }
    ts.forEachChild(n, (child) => visit(child, via))
  }
  visit(effect.body)
}

module.exports = function initialReadObservations(L, diff) {
  const edits = parseChanges(diff)
  const checker = L.prog.getTypeChecker()
  const questions = []
  for (const sf of L.srcs) {
    const file = L.rel(sf.fileName)
    const changed = edits.get(file)
    if (!changed?.size || sf.isDeclarationFile) continue
    if (!sf.statements.some((s) => ts.isImportDeclaration(s) && s.moduleSpecifier.text === "react")) continue
    const bindings = new Map(), effects = []
    L.walk(sf, (n) => {
      if (!ts.isCallExpression(n)) return
      const kind = reactHook(checker, n.expression)
      if (kind === "useState") {
        const first = stateRead(checker, n)
        const scope = owner(n)
        if (!first || !scope) return
        if (!bindings.has(scope)) bindings.set(scope, new Map())
        bindings.get(scope).set(first.symbol, first)
      } else if (kind === "useEffect" || kind === "useLayoutEffect") {
        const effect = unwrap(n.arguments[0])
        if (callback(effect)) effects.push({ scope: owner(n), effect })
      }
    })

    const ref = (i) => "repo/" + file + ":" + i
    for (const { scope, effect } of effects) {
      const states = bindings.get(scope)
      if (!states?.size) continue
      updates(checker, effect, states, (first, again, write, via) => {
        const [start, after, update] = [first.v.read, again, write].map(L.line)
        const lines = new Set([start, after, update])
        // Retain the exact changed anchor when only a hook or invocation changed.
        const hit = (n) => {
          if (!n) return
          const end = sf.getLineAndCharacterOfPosition(n.end).line + 1
          for (let i = L.line(n); i <= end; i++) if (changed.has(i)) return i
        }
        let extra
        if (![...lines].some((i) => changed.has(i))) {
          extra = hit(first.call) || hit(again) || hit(write) || hit(via)
          if (!extra && changed.has(L.line(effect))) extra = L.line(effect)
          if (!extra) return
          lines.add(extra)
        }
        const sites = [...lines].filter((i) => changed.has(i)).map((i) => ({ ref: ref(i) }))
        questions.push({
          kind: "初回参照",
          title: "初回描画とマウント後の参照先",
          fact: "初期値の計算には参照先がない場合の分岐があります（" + ref(start) +
            "）。描画後にも同じ参照元を読み（L" + after + "）、同じ状態を更新する処理があります（L" + update + "）。" +
            (extra ? "関連する変更はL" + extra + "です。" : ""),
          ask: "初回描画で参照先を取得できますか。取得できない場合の初期値と、取得後の更新値を比べ、最初の値で初期化した処理に影響が残らないか確認してください。",
          sites,
          peers: [...lines].filter((i) => !changed.has(i)).map(ref),
        })
        states.delete(first.symbol)
      })
    }
  }
  return questions
}
