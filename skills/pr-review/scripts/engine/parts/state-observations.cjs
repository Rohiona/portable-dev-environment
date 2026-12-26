"use strict"

// Facts for a human/LLM review. An unobserved write is not proof of a bug.
const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const K = ts.SyntaxKind
const unwrap = (n) => n && ts.skipOuterExpressions(n)
const fn = (n) => ts.isFunctionDeclaration(n) || ts.isFunctionExpression(n) || ts.isArrowFunction(n)
const owner = (n) => ts.findAncestor(n, ts.isFunctionLike)
const id = (n) => n && ts.isIdentifier(n)
const prop = (n, key) => n && ts.isPropertyAccessExpression(n) && n.name.text === key
const method = (n, key) => n && ts.isCallExpression(n) && prop(n.expression, key)
const isReturn = (n) =>
  ts.isReturnStatement(n) ||
  (ts.isBlock(n) && n.statements.length === 1 && ts.isReturnStatement(n.statements[0]))
const ref = (L, n) => "repo/" + L.rel(n.getSourceFile().fileName) + ":" + L.line(n)
const last = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.end).line + 1
const literal = (expr) => {
  const v = unwrap(expr)
  if (!v) return
  if (v.kind === K.NullKeyword) return "null"
  if (v.kind === K.FalseKeyword) return "false"
  if (v.kind === K.TrueKeyword) return "true"
  if (id(v) && v.text === "undefined") return "undefined"
}

function binding(checker, n) {
  let s = n && checker.getSymbolAtLocation(n)
  if (s?.flags & ts.SymbolFlags.Alias) s = checker.getAliasedSymbol(s)
  return s?.declarations?.length === 1 ? s.declarations[0] : undefined
}

function hook(checker, call) {
  if (!call || !ts.isCallExpression(call)) return
  const v = call.expression
  if (!id(v) && !ts.isPropertyAccessExpression(v)) return
  const base = id(v) ? v : v.expression
  if (!id(base)) return
  const d = checker.getSymbolAtLocation(base)?.declarations?.[0]
  if (!d || ts.findAncestor(d, ts.isImportDeclaration)?.moduleSpecifier.text !== "react") return
  if (id(v) && ts.isImportSpecifier(d)) return (d.propertyName || d.name).text
  if (!id(v) && (ts.isImportClause(d) || ts.isNamespaceImport(d))) return v.name.text
}

function scalar(d, checker) {
  if (!d.initializer) return
  const scope = owner(d)
  if (!scope) {
    if (
      id(d.name) &&
      ts.isVariableStatement(d.parent.parent) &&
      ts.isSourceFile(d.parent.parent.parent) &&
      d.parent.flags & ts.NodeFlags.Let
    )
      return { key: d, name: d.name.text, type: "module", reset: "false" }
    return
  }
  const init = unwrap(d.initializer)
  const kind = hook(checker, init)
  if (kind !== "useRef" && kind !== "useState") return
  const reset = init.arguments.length ? literal(init.arguments[0]) : "undefined"
  if (!reset) return
  if (kind === "useRef" && id(d.name)) return { key: d, name: d.name.text, type: kind, scope, reset }
  if (kind === "useState" && ts.isArrayBindingPattern(d.name)) {
    const [key, setter] = d.name.elements
    if (id(key?.name) && id(setter?.name))
      return { key, setter, name: key.name.text, type: kind, scope, reset }
  }
}

// Visit only the active callback. Writes inside unrelated nested functions
// don't establish that the outer callback resets anything.
function visitBody(root, visit) {
  function walk(n) {
    if (ts.isFunctionLike(n)) return
    visit(n)
    ts.forEachChild(n, walk)
  }
  if (root) walk(root)
}

function getterOf(f) {
  const body = f.body
  if (!body) return
  if (!ts.isBlock(body)) return unwrap(body)
  if (body.statements.length === 1 && ts.isReturnStatement(body.statements[0]))
    return unwrap(body.statements[0].expression)
}

function functionFor(checker, expr) {
  const d = binding(checker, expr)
  if (d && ts.isFunctionDeclaration(d)) return d
  const value = d && ts.isVariableDeclaration(d) && unwrap(d.initializer)
  if (value && fn(value)) return value
}

function eventOf(n) {
  const f = owner(n)
  const call = f?.parent
  if (!method(call, "addEventListener") || call.arguments[1] !== f) return
  const event = call.arguments[0]
  if (
    event &&
    ts.isStringLiteralLike(event) &&
    /^(popstate|hashchange|pagehide|pageshow|beforeunload|unload|visibilitychange|blur|focus)$/.test(
      event.text,
    )
  )
    return event.text
}

// Identify a failure path in the function receiving the flag. The reviewer
// still has to establish whether the failure reaches that particular caller.
function failureValue(checker, read) {
  const outer = ts.findAncestor(read.parent, (n) => ts.isCallExpression(n) || ts.isFunctionLike(n))
  if (!outer || !ts.isCallExpression(outer)) return
  const helper = functionFor(checker, outer.expression)
  if (!helper?.body || helper.getSourceFile().isDeclarationFile) return
  let path
  visitBody(helper.body, (n) => {
    if (path) return
    if (method(n, "catch")) {
      const handler = n.arguments[0]
      if (handler && fn(handler) && literal(getterOf(handler)) === "null") path = handler
    } else if (ts.isCatchClause(n)) {
      visitBody(n.block, (x) => {
        if (ts.isReturnStatement(x) && literal(x.expression) === "null") path = x
      })
    }
  })
  return path
}

function sharedEffect(checker, call) {
  function effect(n) {
    if (!ts.isCallExpression(n)) return false
    const p = n.expression
    if (!ts.isPropertyAccessExpression(p)) return false
    const receiver = p.expression
    if (["pushState", "replaceState"].includes(p.name.text)) {
      const base = prop(receiver, "history") ? receiver.expression : receiver
      return id(base) && base.text === (base === receiver ? "history" : "window") && !binding(checker, base)
    }
    return (
      id(receiver) &&
      ["window", "document"].includes(receiver.text) &&
      p.name.text === "dispatchEvent" &&
      !binding(checker, receiver)
    )
  }
  if (effect(call)) return call
  const helper = id(call.expression) && functionFor(checker, call.expression)
  if (!helper?.body || helper.getSourceFile() !== call.getSourceFile()) return
  let site
  visitBody(helper.body, (n) => {
    if (!site && effect(n)) site = n
  })
  return site
}

// Pair success continuations by the declaration of the operation, not by
// the spelling of a method on an arbitrary receiver.
function operation(checker, expr) {
  const call = unwrap(expr)
  if (!call || !ts.isCallExpression(call) || !id(call.expression)) return
  const local = checker.getSymbolAtLocation(call.expression)
  return binding(checker, call.expression) || local
}

function handlerBody(checker, expr) {
  if (!expr) return
  if (fn(expr)) return expr.body
  const match = id(expr) && functionFor(checker, expr)
  if (match && match.getSourceFile() === expr.getSourceFile()) return match.body
}

function chained(call, name) {
  const p = call?.parent
  return prop(p, name) && p.expression === call && ts.isCallExpression(p.parent) ? p.parent : undefined
}

function continuations(checker, node) {
  if (method(node, "then") || method(node, "catch")) {
    const [yes, no] = node.arguments
    const key = operation(checker, node.expression.expression)
    const reject = chained(node, "catch")
    const finish = chained(reject || node, "finally")
    const successBody = method(node, "then") && handlerBody(checker, yes)
    return {
      success:
        key && successBody
          ? {
              key,
              body: successBody,
              rejected: handlerBody(checker, no || reject?.arguments[0]),
              cleanup: handlerBody(checker, finish?.arguments[0]),
            }
          : null,
      failure: handlerBody(checker, method(node, "catch") ? yes : no),
    }
  }
  if (ts.isTryStatement(node)) {
    const awaits = []
    visitBody(node.tryBlock, (x) => {
      if (ts.isAwaitExpression(x)) awaits.push(x)
    })
    const key = awaits.length === 1 && operation(checker, awaits[0].expression)
    return {
      success: key
        ? {
            key,
            body: node.tryBlock,
            after: awaits[0].end,
            rejected: node.catchClause?.block,
            cleanup: node.finallyBlock,
          }
        : null,
      failure: node.catchClause?.block,
    }
  }
}

// Calls to the same service may serve unrelated jobs. Associate a missing
// reset only with a failure handler using this particular gate. Follow at
// most one local helper or one explicitly named browser event.
function findUse(checker, body, candidates, listeners) {
  let found
  function visit(n) {
    if (!found && candidates.includes(n)) found = n
  }
  visitBody(body, (n) => {
    visit(n)
    if (found || !ts.isCallExpression(n)) return
    if (id(n.expression)) {
      const helper = functionFor(checker, n.expression)
      if (helper?.body && helper.getSourceFile() === n.getSourceFile()) visitBody(helper.body, visit)
    }
    if (!listeners || !method(n, "dispatchEvent")) return
    const event = n.arguments[0]
    if (!event || !ts.isNewExpression(event)) return
    const key = browserEvent(checker, n, event.arguments?.[0])
    if (key) for (const b of listeners.get(key) || []) visitBody(b, visit)
  })
  return found
}

function browserEvent(checker, call, event) {
  if (!event || !ts.isStringLiteralLike(event)) return
  const receiver = call.expression.expression
  if (id(receiver) && ["window", "document"].includes(receiver.text) && !binding(checker, receiver))
    return receiver.text + ":" + event.text
}

function interrupt(block, before) {
  let early
  visitBody(block, (n) => {
    if (!ts.isIfStatement(n) || n.end > before.pos || !isReturn(n.thenStatement)) return
    const test = unwrap(n.expression)
    if (prop(test, "aborted")) early = n
  })
  return early
}

// A removed assignment has no line in the new file. Keep the next line as
// an anchor only when it is inside the success callback under comparison.
function gaps(diff) {
  const result = new Map()
  let file,
    removed = false
  for (const row of diff.split("\n")) {
    if (row.startsWith("===== ")) file = row.slice(6)
    if (file && row.startsWith("     - ")) {
      removed = true
      continue
    }
    if (!removed) continue
    const line = /^ *(\d+) [ +] /.exec(row)
    if (line) {
      if (!result.has(file)) result.set(file, new Set())
      result.get(file).add(Number(line[1]))
    }
    removed = false
  }
  return result
}

module.exports = function stateObservations(L, diff) {
  const checker = L.prog.getTypeChecker()
  const edits = parseChanges(diff)
  const deleted = gaps(diff)
  const changed = (n) => edits.get(L.rel(n.getSourceFile().fileName))?.has(L.line(n))
  function changedBlock(body) {
    const file = L.rel(body.getSourceFile().fileName)
    const end = last(body)
    for (let i = L.line(body) + 1; i <= end; i++) {
      if (edits.get(file)?.has(i) || deleted.get(file)?.has(i)) return "repo/" + file + ":" + i
    }
  }
  const sources = L.srcs.filter(
    (sf) =>
      !sf.isDeclarationFile &&
      !/(^|\/)(__tests__|__mocks__|tests?|test-support|fixtures?|e2e|stories|mocks?)\/|\.(?:test|spec|stories|fake)\./i.test(
        L.rel(sf.fileName),
      ),
  )
  const states = new Map(),
    setters = new Map(),
    getters = new Map()
  const bodies = new Map(),
    failures = [],
    listeners = new Map()
  const questions = []
  const add = (state, category, title, rows, ask) => {
    const evidence = [state.key, ...rows.map(([, node]) => node)]
    const refs = (xs) => [...new Set(xs.map((x) => ref(L, x)))]
    const sites = refs(evidence.filter(changed))
    if (!sites.length) {
      const anchor = evidence.filter(ts.isBlock).map(changedBlock).find(Boolean)
      if (!anchor) return
      sites.push(anchor)
    }
    const peers = refs(evidence).filter((r) => !sites.includes(r))
    const file = L.rel(state.key.getSourceFile().fileName)
    const where = (n) => {
      const range = ts.isBlock(n) && last(n) > L.line(n) ? "–" + last(n) : ""
      return (L.rel(n.getSourceFile().fileName) === file ? "L" + L.line(n) : ref(L, n)) + range
    }
    const scope = state.type === "module" ? "モジュールで共有" : state.type + " でインスタンスごと"
    const details = rows.map(([role, n]) => role + " " + where(n)).join("、")
    questions.push({
      kind: "状態",
      category,
      title: state.name + "　" + title,
      fact: ref(L, state.key) + "（" + scope + "）。" + details + "。",
      ask,
      sites: sites.map((ref) => ({ ref })),
      peers,
    })
  }
  function register(d) {
    const value = scalar(d, checker)
    if (!value || !/^[\p{L}\p{N}_$]{1,64}$/u.test(value.name)) return
    const s = { ...value, marks: [], clears: [], guards: [], reads: [] }
    states.set(s.key, s)
    if (s.setter) setters.set(s.setter, s)
  }
  // Index hook declarations in changed files and top-level lets in all files.
  for (const sf of sources) {
    if (edits.has(L.rel(sf.fileName))) {
      L.walk(sf, (n) => {
        if (ts.isVariableDeclaration(n)) register(n)
      })
    } else {
      for (const stmt of sf.statements)
        if (ts.isVariableStatement(stmt) && stmt.declarationList.flags & ts.NodeFlags.Let)
          stmt.declarationList.declarations.forEach(register)
    }
  }
  if (!states.size) return []
  function lookup(n) {
    n = unwrap(n)
    const isRef = prop(n, "current")
    const k = isRef ? n.expression : n
    if (!id(k)) return
    const s = states.get(binding(checker, k))
    if (s && (s.type === "useRef") === isRef) return s
  }
  function write(s, n, value) {
    if (!s) return
    const v = literal(value)
    if (s.type === "module" && v !== "true" && v !== "false") s.unknown = true
    if (v === s.reset) s.clears.push(n)
    else s.marks.push(n)
  }
  const interesting = new Set([...states.keys()].map((d) => d.getSourceFile()))
  for (const sf of interesting)
    L.walk(sf, (n) => {
      if (ts.isBinaryExpression(n) && n.operatorToken.kind === K.EqualsToken)
        write(lookup(n.left), n, n.right)
      if (ts.isCallExpression(n) && setters.size && id(n.expression) && n.arguments.length === 1)
        write(setters.get(binding(checker, n.expression)), n, n.arguments[0])
      if (fn(n)) {
        const ret = getterOf(n)
        const s = ret && lookup(ret)
        if (s?.type === "module") getters.set(n, s)
      }
      if (ts.isIfStatement(n) && isReturn(n.thenStatement)) {
        visitBody(n.expression, (x) => {
          if (id(x) || prop(x, "current")) {
            const s = lookup(x)
            if (s && s.type !== "module") s.guards.push(n)
          }
        })
      }
      if (method(n, "addEventListener")) {
        const key = browserEvent(checker, n, n.arguments[0])
        const body = handlerBody(checker, n.arguments[1])
        if (key && body) {
          if (!listeners.has(key)) listeners.set(key, [])
          listeners.get(key).push(body)
        }
      }
      const pair = continuations(checker, n)
      if (pair?.success) {
        const key = pair.success.key
        if (!bodies.has(key)) bodies.set(key, [])
        bodies.get(key).push(pair.success)
      }
      if (pair?.failure) failures.push(pair.failure)
    })
  const eligible = (s) =>
    s && !s.unknown && s.marks.length && s.clears.length && s.clears.every((c) => eventOf(c))
  if ([...states.values()].some((s) => s.type === "module" && eligible(s))) {
    // Trace simple getters across import aliases as well as direct flag reads.
    for (const sf of sources) {
      if (!interesting.has(sf) && !edits.get(L.rel(sf.fileName))?.size) {
        // Include unchanged users of a changed module, even for aliased imports.
        const connected = sf.statements.some((s) => {
          if (!ts.isImportDeclaration(s) || !s.importClause) return false
          const imports = s.importClause.namedBindings
          if (imports && ts.isNamespaceImport(imports)) {
            const dep = binding(checker, s.moduleSpecifier)
            return dep && interesting.has(dep.getSourceFile())
          }
          const names = [s.importClause.name, ...(imports?.elements || []).map((x) => x.name)]
          return names.some(
            (n) => n && (getters.has(functionFor(checker, n)) || states.has(binding(checker, n))),
          )
        })
        if (!connected) continue
      }
      L.walk(sf, (n) => {
        let state
        if (ts.isCallExpression(n)) state = getters.get(functionFor(checker, n.expression))
        else if (id(n) && n.parent.name !== n) state = lookup(n)
        if (state?.type !== "module" || !eligible(state)) return
        const parent = n.parent
        if (ts.isBinaryExpression(parent) && parent.left === n && parent.operatorToken.kind === K.EqualsToken)
          return
        if (getters.has(owner(n)) || ts.isImportSpecifier(parent) || ts.isExportSpecifier(parent)) return
        state.reads.push(n)
      })
    }
  }
  for (const state of states.values()) {
    const { marks, clears, guards, reads } = state
    if (!marks.length) continue
    if (state.type === "module") {
      if (!reads.length || !eligible(state)) continue
      const read = reads.find(changed) || reads[0]
      const mark = marks.find(changed) || marks[0]
      const labels = [...new Set(clears.map(eventOf))].join("・")
      const failed = failureValue(checker, read)
      add(
        state,
        "event-reset",
        "画面を移った後のフラグ",
        [
          ["true に設定", mark],
          ["false の直接代入を確認したイベント " + labels, clears[0]],
          ["読み取り", read],
          ...(failed ? [["呼び先で失敗を null に変換", failed]] : []),
        ],
        "取得や保存に失敗してから、解除イベントを通らずに別の画面を開くとどうなりますか。前の操作を引き継いで、押していないのに処理が始まりませんか。",
      )
      continue
    }
    if (!guards.length) continue
    const guard = guards.find(changed) || guards[0]
    const local = (n) => ts.findAncestor(n, (p) => p === state.scope)
    for (const all of bodies.values()) {
      const group = all.filter((b) => local(b.body))
      if (group.length < 2) continue
      const variants = group.map(({ body, after, rejected, cleanup }) => {
        const assignments = after ? clears.filter((n) => n.pos >= after) : clears
        const reset = findUse(checker, body, assignments) || findUse(checker, cleanup, clears)
        const linked = findUse(checker, rejected, [...marks, ...guards], listeners)
        return { body, reset, linked }
      })
      const v = variants.find((x) => x.reset && changed(x.reset)) || variants.find((x) => x.reset)
      const missing = variants.filter((x) => !x.reset && x.linked)
      const other =
        missing.find((x) => changed(x.body) || changed(x.linked) || changedBlock(x.body)) || missing[0]
      if (!v || !other) continue
      add(
        state,
        "success-reset",
        "成功時の初期化の違い",
        [
          ["失敗時の参照・記録", other.linked],
          ["早期終了の条件", guard],
          ["成功時の初期化", v.reset],
          ["同じ呼び出しの別の成功処理では直接の初期化を確認できず", other.body],
        ],
        "失敗 → 同じ条件で再試行して成功 → 戻って再び失敗、の順で追ってください。前回の印で今回の結果や通知が消えませんか。",
      )
    }
    for (const block of failures) {
      if (!local(block)) continue
      const steps = []
      visitBody(block, (n) => {
        if (marks.includes(n)) steps.push(n)
      })
      for (const step of steps) {
        const stop = interrupt(block, step)
        if (!stop) continue
        let shared
        visitBody(block, (n) => {
          if (n.pos >= step.end && !shared && ts.isCallExpression(n)) {
            const effect = sharedEffect(checker, n)
            if (effect) shared = { call: n, effect }
          }
        })
        if (!shared) continue
        add(
          state,
          "cancel-scope",
          "中断と共有操作の範囲",
          [
            ["中断時に終了", stop],
            ["失敗処理で記録", step],
            ...(shared.call === shared.effect ? [] : [["呼び出し", shared.call]]),
            ["ページ全体に影響する処理", shared.effect],
            ["早期終了の条件", guard],
          ],
          "同じ部品を2つ置き、先に失敗した側が共有状態を変え、もう一方が中断した後の再取得も失敗したら、処理や通知が重複しませんか。",
        )
        break
      }
    }
  }
  return questions
}
