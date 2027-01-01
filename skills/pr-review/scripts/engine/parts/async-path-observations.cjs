"use strict"
const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const { compactRefs } = require("./observation-refs.cjs")

function wrapped(n) {
  for (let p = n; p.parent && !ts.isFunctionLike(p.parent); p = p.parent)
    if (ts.isTryStatement(p.parent) && p.parent.tryBlock === p && p.parent.catchClause) return true
  return false
}

function operation(n) {
  if (ts.isPropertyAccessExpression(n)) n = n.name
  return ts.isIdentifier(n) && n.text.length <= 48 ? n.text : "呼び出し"
}

module.exports = function asyncPaths(L, diff) {
  const edits = parseChanges(diff), ck = L.prog.getTypeChecker(), questions = []
  for (const sf of L.srcs) {
    const file = L.rel(sf.fileName), changed = edits.get(file)
    if (!changed?.size || sf.isDeclarationFile || sf.parseDiagnostics.length) continue
    const ref = n => "repo/" + file + ":" + L.line(n)
    function emit(title, fact, ask, nodes) {
      const sites = [...new Set(nodes.filter(n => changed.has(L.line(n))).map(ref))]
      if (!sites.length) return
      const refs = [...new Set(nodes.map(ref))]
      questions.push({ kind: "非同期処理", title, fact: fact + "（" + compactRefs(refs) + "）。", ask,
        sites: sites.map(ref => ({ ref })), peers: refs.filter(r => !sites.includes(r)) })
    }

    L.walk(sf, call => {
      if (!ts.isCallExpression(call) || ts.isPropertyAccessExpression(call.parent)) return
      const handlers = new Map()
      let base = call
      while (ts.isCallExpression(base) && ts.isPropertyAccessExpression(base.expression)) {
        const name = base.expression.name
        if (!["then", "catch", "finally"].includes(name.text)) break
        if (handlers.has(name.text) || base.arguments.length !== 1) return
        handlers.set(name.text, name)
        base = base.expression.expression
      }
      if (!handlers.size || !ts.isCallExpression(base)) return
      const api = base.expression
      if (ts.isPropertyAccessExpression(api) && ts.isIdentifier(api.expression) &&
          api.expression.text === "Promise" && api.name.text === "all" &&
          !ck.getSymbolAtLocation(api.expression)?.declarations?.length && handlers.has("then")) {
        const list = base.arguments[0]
        if (!list || !ts.isArrayLiteralExpression(list) || list.elements.length < 2 ||
            !list.elements.every(ts.isIdentifier)) return
        const origins = list.elements.map(n => ck.getSymbolAtLocation(n)?.valueDeclaration)
        if (new Set(origins).size !== origins.length || !origins.every(d =>
          d && d.getSourceFile() === sf && ts.isVariableDeclaration(d) &&
          (d.parent.flags & ts.NodeFlags.Const) && d.initializer && ts.isCallExpression(d.initializer))) return
        const names = list.elements.map(operation).join("、")
        const nodes = [base, ...origins, ...handlers.values()]
        emit("並列処理の待ち合わせ", "複数の処理を開始して全件の完了を待ちます",
          names + " の完了順を入れ替えてください。先に開始できる表示や操作も待たせていませんか。", nodes)
        if (handlers.has("catch") && handlers.get("catch").pos > handlers.get("then").pos)
          emit("並列処理の失敗時の案内", "複数の処理に共通の catch があります",
            names + " を一つずつ失敗させたとき、案内や復旧手順は実際に失敗した処理に合っていますか。", nodes)
        return
      }
      // The argument expression runs before the first promise exists.
      if (!handlers.has("catch") || !handlers.has("finally") || wrapped(call)) return
      const nested = base.arguments.filter(ts.isCallExpression)
      if (!nested.length) return
      emit("非同期処理の開始前の例外", "引数を評価してから呼び出し、戻り値に catch と finally を接続します",
        operation(api) + " の引数 " + nested.map(n => operation(n.expression)).join("、") +
        " がその場で例外を投げると、後始末や次の処理の予約は実行されますか。",
        [base, ...nested, ...handlers.values()])
    })
  }
  return questions
}
