"use strict"

// Work backwards from a state transition. A regular expression used only
// to read a value for display is not a completion condition.
const { ts } = require("../ast-try/lib.cjs")
const { compactRefs, reactHook } = require("./observation-refs.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const K = ts.SyntaxKind
const unwrap = (n) => n && ts.skipOuterExpressions(n)

function declaration(checker, n) {
  if (!n || !ts.isIdentifier(n)) return
  const defs = checker.getSymbolAtLocation(n)?.declarations
  if (defs?.length === 1 && defs[0].getSourceFile() === n.getSourceFile()) return defs[0]
}

function constant(d) {
  if (d && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const) return unwrap(d.initializer)
}

function stateSetter(checker, call) {
  const d = declaration(checker, unwrap(call.expression))
  if (!d || !ts.isBindingElement(d) || !ts.isArrayBindingPattern(d.parent) || d.parent.elements[1] !== d) return
  const init = constant(d.parent.parent)
  return init && ts.isCallExpression(init) && reactHook(checker, init.expression) === "useState"
}

function inputOf(checker, call) {
  const method = unwrap(call.expression)
  if (!ts.isPropertyAccessExpression(method) || call.arguments.length !== 1) return
  const name = method.name.text
  if (!["exec", "test", "match"].includes(name)) return
  const [re, input] = name === "match" ? [call.arguments[0], method.expression] : [method.expression, call.arguments[0]]
  const arg = unwrap(re)
  const pattern = constant(declaration(checker, arg)) || arg
  if (pattern.kind === K.RegularExpressionLiteral) return { pattern, input, name }
}

function readKind(checker, n) {
  if (ts.isPropertyAccessExpression(n)) {
    const value = unwrap(n.expression)
    if (ts.isPropertyAccessExpression(value) && value.name.text === "style") return "style"
    if (
      ts.isCallExpression(value) &&
      ts.isIdentifier(value.expression) &&
      value.expression.text === "getComputedStyle" &&
      !declaration(checker, value.expression)
    )
      return "getComputedStyle()"
    if (n.name.text === "className") return "className"
  }
  if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) && n.expression.name.text === "getAttribute") {
    const key = n.arguments[0]
    if (key && ts.isStringLiteralLike(key) && ["style", "class"].includes(key.text)) return key.text + " 属性"
  }
}

// A single return after local declarations lets a predicate be factored
// out without treating other branches or callback bodies as its result.
function returned(fn) {
  if (
    !fn?.body || !ts.isFunctionLike(fn) || fn.parameters.length || fn.asteriskToken ||
    fn.modifiers?.some((m) => m.kind === K.AsyncKeyword)
  ) return
  if (!ts.isBlock(fn.body)) return fn.body
  const list = fn.body.statements
  if (list.length && list.slice(0, -1).every(ts.isVariableStatement) && ts.isReturnStatement(list.at(-1)))
    return list.at(-1).expression
}

module.exports = function formatGuards(L, diff, { warnings = [] } = {}) {
  const edits = parseChanges(diff)
  const checker = L.prog.getTypeChecker()
  const questions = []
  for (const sf of L.srcs) {
    const file = L.rel(sf.fileName)
    const changed = edits.get(file)
    if (sf.isDeclarationFile || !changed?.size) continue
    const byMatch = new Map()
    const ref = (i) => "repo/" + file + ":" + i
    let remaining = 8192
    let limited = false
    function record(call, read, path) {
      const group = byMatch.get(call) || { read, refs: new Set(), sites: new Set() }
      for (const n of path) {
        const start = L.line(n)
        const end = sf.getLineAndCharacterOfPosition(n.end).line + 1
        group.refs.add(ref(start))
        for (let i = start; i <= end; i++) {
          if (changed.has(i)) {
            group.sites.add(ref(i))
            break
          }
        }
      }
      byMatch.set(call, group)
    }

    // "tested" separates a truth test from saving the match itself.
    function trace(expr, path, tested = true) {
      const n = unwrap(expr)
      if (!n || path.includes(n)) return
      if (path.length > 24 || --remaining < 0) {
        limited = true
        return
      }
      const route = [n, ...path]
      if (ts.isIdentifier(n)) return trace(constant(declaration(checker, n)), route, tested)
      if (ts.isConditionalExpression(n)) return trace(n.condition, route)
      if (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken) return trace(n.operand, route)
      if (ts.isBinaryExpression(n)) {
        const op = n.operatorToken.getText()
        if (["==", "===", "!=", "!==", "&&", "||"].includes(op)) {
          trace(n.left, route)
          trace(n.right, route, tested || !["&&", "||"].includes(op))
        }
        return
      }
      if (!ts.isCallExpression(n)) return
      if (!n.arguments.length) {
        const d = declaration(checker, unwrap(n.expression))
        return trace(returned(constant(d) || d), route, tested)
      }
      const match = inputOf(checker, n)
      if (!match || (!tested && match.name !== "test")) return
      const inputs = [match.pattern, ...route]
      let value = unwrap(match.input)
      while (value && ts.isIdentifier(value) && !inputs.includes(value)) {
        if (inputs.length >= 32) {
          limited = true
          return
        }
        inputs.unshift(value)
        value = constant(declaration(checker, value))
      }
      const read = value && readKind(checker, value)
      if (read) record(n, read, [value, ...inputs])
    }

    L.walk(sf, (call) => {
      if (!ts.isCallExpression(call) || !stateSetter(checker, call)) return
      trace(call.arguments[0], [call], false)
      for (let part = call, n = call.parent; n && !ts.isFunctionLike(n); part = n, n = n.parent) {
        if (ts.isIfStatement(n) && n.expression !== part) trace(n.expression, [call])
        if (ts.isConditionalExpression(n) && n.condition !== part) trace(n.condition, [call])
        if (ts.isBinaryExpression(n) && n.right === part && ["&&", "||"].includes(n.operatorToken.getText()))
          trace(n.left, [call])
      }
    })
    if (limited) warnings.push(file + " の表示形式に依存する条件の追跡が上限に達しました。")
    for (const { read, refs, sites } of byMatch.values()) {
      if (!sites.size) continue
      const all = new Set([...refs, ...sites])
      questions.push({
        kind: "表示形式",
        title: "表示用の文字列を使った状態更新の判定",
        fact: read + " の値を正規表現で判定し、その結果を状態更新に使います（" + compactRefs(all) + "）。",
        ask: "空白や単位などの表記が変わって正規表現に一致しないとき、更新はどうなりますか。表示形式に依存せずに判定できますか。",
        sites: [...sites].map((ref) => ({ ref })),
        peers: [...refs].filter((r) => !sites.has(r)),
      })
    }
  }
  return questions
}
