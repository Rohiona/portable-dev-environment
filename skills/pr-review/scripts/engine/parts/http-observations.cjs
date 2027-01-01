"use strict"

const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const K = ts.SyntaxKind
const unwrap = (n) => n && ts.skipOuterExpressions(n)
const bodyMethods = new Set(["json", "text", "arrayBuffer", "bytes", "blob", "formData"])

function request(d, checker) {
  if (!ts.isIdentifier(d.name) || !(d.parent.flags & ts.NodeFlags.Const)) return
  const init = unwrap(d.initializer)
  if (!init || !ts.isAwaitExpression(init)) return
  const call = unwrap(init.expression)
  if (!ts.isCallExpression(call) || ts.isOptionalChain(call)) return
  const callee = unwrap(call.expression)
  const global = ts.isPropertyAccessExpression(callee) && callee.name.text === "fetch"
  const base = global ? callee.expression : callee
  // The snapshot has no default library. globalThis can have a synthetic
  // symbol with no declaration. Imports have declarations even if unresolved.
  if (!ts.isIdentifier(base) || checker.getSymbolAtLocation(base)?.declarations?.length) return
  if (global ? ["globalThis", "window"].includes(base.text) : base.text === "fetch") return call
}

function exits(s) {
  if (!s) return false
  if (ts.isBlock(s)) return exits(s.statements.at(-1))
  if (ts.isIfStatement(s)) return exits(s.thenStatement) && exits(s.elseStatement)
  return ts.isThrowStatement(s) || ts.isReturnStatement(s)
}

module.exports = function httpObservations(L, diff, { warnings = [] } = {}) {
  const edits = parseChanges(diff)
  const checker = L.prog.getTypeChecker()
  const questions = []
  for (const sf of L.srcs) {
    const file = L.rel(sf.fileName)
    const changed = edits.get(file)
    if (sf.isDeclarationFile || !changed?.size) continue
    let limited = false
    const ref = (line) => "repo/" + file + ":" + line
    function hit(n) {
      const end = sf.getLineAndCharacterOfPosition(n.end).line + 1
      for (let i = L.line(n); i <= end; i++) if (changed.has(i)) return ref(i)
    }

    function inspect(d, call) {
      const stmt = d.parent.parent
      const symbol = checker.getSymbolAtLocation(d.name)
      if (!symbol || !ts.isVariableStatement(stmt) || !ts.isBlock(stmt.parent)) return
      const aliases = new Map([[symbol, []]])
      function trace(expr) {
        const n = unwrap(expr)
        if (!n || !ts.isIdentifier(n)) return
        const key = ts.isShorthandPropertyAssignment(n.parent)
          ? checker.getShorthandAssignmentValueSymbol(n.parent)
          : checker.getSymbolAtLocation(n)
        return aliases.get(key)
      }
      function field(expr) {
        const n = unwrap(expr)
        if (ts.isPropertyAccessExpression(n) && trace(n.expression)) return n.name.text
      }
      function checked(expr) {
        const n = unwrap(expr)
        if (field(n) === "ok") return true
        if (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken) return checked(n.operand)
        if (!ts.isBinaryExpression(n)) return false
        const op = n.operatorToken.getText()
        if (op === "&&" || op === "||") return checked(n.left) && checked(n.right)
        if (!["==", "===", "!=", "!==", "<", "<=", ">", ">="].includes(op)) return false
        return [n.left, n.right].some((x) => ["status", "ok"].includes(field(x)))
      }

      const source = hit(call)
      let gap, done
      // Keep the per-request scan local even in large generated functions.
      let remaining = 2048
      function read(n, method, route) {
        const body = hit(n)
        const sites = [...new Set([source, body].filter(Boolean))]
        if (!sites.length) return
        const refs = new Set([source || ref(L.line(call)), ...route, body || ref(L.line(n))])
        const fact = "fetch の応答を " + method + "() で読み取ります（" + [...refs].join("、") + "）。"
        if (gap) refs.add(gap)
        questions.push({
          kind: "HTTP応答",
          title: gap ? "応答を受け取ってから本文を読むまでの処理" : "本文を読む前の HTTP ステータスの確認",
          fact:
            fact +
            (gap
              ? "途中の応答の使い方を追えず（" + gap + "）、ステータスを確認したかは不明です。"
              : "この応答の ok や status で本文を読むかどうかを決める直接の分岐を確認できませんでした。"),
          ask: "4xx や 5xx でも本文が読めたとき、成功時のデータとどこで区別しますか。",
          sites: sites.map((ref) => ({ ref })),
          peers: [...refs].filter((r) => !sites.includes(r)),
        })
        done = true
      }

      // A branch controls its arms, but only a terminating arm controls
      // subsequent statements. A log or a catch alone has no such effect.
      function statements(list, from = 0) {
        for (let i = from; i < list.length && !done && remaining > 0; i++) {
          const s = list[i]
          if (ts.isIfStatement(s) && checked(s.expression)) {
            if (exits(s.thenStatement) || exits(s.elseStatement)) break
            continue
          }
          visit(s)
          if (exits(s)) break
        }
      }
      function visit(n) {
        if (done || --remaining < 0 || ts.isFunctionLike(n) || ts.isClassLike(n)) return
        if (ts.isBlock(n)) return statements(n.statements)
        if (ts.isIfStatement(n) && checked(n.expression)) return
        if (ts.isSwitchStatement(n) && field(n.expression) === "status") return
        if (ts.isConditionalExpression(n) && checked(n.condition)) return
        if (
          ts.isBinaryExpression(n) &&
          [K.AmpersandAmpersandToken, K.BarBarToken].includes(n.operatorToken.kind) &&
          checked(n.left)
        ) {
          gap ||= ref(L.line(n.left))
          return
        }
        if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.parent.flags & ts.NodeFlags.Const) {
          const route = trace(n.initializer)
          const key = route && checker.getSymbolAtLocation(n.name)
          if (key) {
            aliases.set(key, [...route, ref(L.line(n))])
            return
          }
        }
        if (ts.isCallExpression(n)) {
          const target = unwrap(n.expression)
          const method = field(target)
          if (bodyMethods.has(method)) return read(n, method, trace(target.expression))
        }
        // A saved boolean or an argument to a validator may encode a
        // check we cannot trace. Logging the status alone isn't a guard.
        if (ts.isPropertyAccessExpression(n) && ["ok", "status"].includes(field(n))) {
          const parent = n.parent
          if (
            ts.isCallExpression(parent) &&
            /^(?:.*\.)?(log|warn|info|debug|trace|error)$/.test(parent.expression.getText())
          )
            return
          gap ||= ref(L.line(n))
          return
        }
        if (ts.isIdentifier(n) && trace(n)) gap ||= ref(L.line(n))
        ts.forEachChild(n, visit)
      }
      const declarations = d.parent.declarations
      for (let i = declarations.indexOf(d) + 1; i < declarations.length; i++) visit(declarations[i])
      const list = stmt.parent.statements
      statements(list, list.indexOf(stmt) + 1)
      if (remaining <= 0 && !done) limited = true
    }

    L.walk(sf, (n) => {
      if (!ts.isVariableDeclaration(n)) return
      const call = request(n, checker)
      if (call) inspect(n, call)
    })
    if (limited) warnings.push(file + " の HTTP 応答の追跡が上限に達しました。本文を読む前の判定を確認してください。")
  }
  return questions
}
