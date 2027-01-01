"use strict"

const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const { compactRefs } = require("./observation-refs.cjs")
const K = ts.SyntaxKind
const unwrap = (n) => n && ts.skipOuterExpressions(n)
const method = (n, name) => n && ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression)
  && n.expression.name.text === name && n.arguments.length === 1
const assigned = (n) => n && ts.isBinaryExpression(n) && n.operatorToken.kind === K.EqualsToken
const callback = (n) => n && (ts.isArrowFunction(n) || ts.isFunctionExpression(n))
const symbol = (ck, n) => n && ts.isIdentifier(n) && ck.getSymbolAtLocation(n)
const globalName = (ck, n) => ts.isIdentifier(n) && !ck.getSymbolAtLocation(n)?.declarations?.length && n.text

function singleAction(fn) {
  if (!callback(fn)) return
  if (!ts.isBlock(fn.body)) return unwrap(fn.body)
  const stmts = fn.body.statements
  if (stmts.length === 1 && ts.isExpressionStatement(stmts[0])) return unwrap(stmts[0].expression)
}

// A handler that calls a recovery function, cancels work or rethrows is
// outside this check. Logging must not itself contain a call or assignment.
function loggingOnly(ck, fn) {
  if (callback(fn) && ts.isBlock(fn.body) && !fn.body.statements.length) return true
  const call = singleAction(fn)
  if (!call || !ts.isCallExpression(call)) return false
  const log = call.expression
  return ts.isPropertyAccessExpression(log) && globalName(ck, log.expression) === "console" &&
    ["log", "info", "warn", "error", "debug"].includes(log.name.text) &&
    call.arguments.every(a => ts.isIdentifier(a) || ts.isStringLiteralLike(a))
}

// The function or object must come from outside this scheduled callback.
// A new instance created by the loop itself is not shared between attempts.
function captured(ck, call, loop) {
  const callee = unwrap(call.expression)
  const base = ts.isPropertyAccessExpression(callee) ? callee.expression : callee
  let d = symbol(ck, base)?.valueDeclaration
  if (!d || d.getSourceFile() !== loop.getSourceFile() || d.getStart() >= loop.getStart()) return
  const origin = d
  while (ts.isBindingElement(d)) d = d.parent.parent
  if (ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const) {
    const init = unwrap(d.initializer)
    if (init && (ts.isAwaitExpression(init) || ts.isCallExpression(init) || ts.isNewExpression(init))) return origin
  }
  if (ts.isParameter(d) && callback(d.parent) && method(d.parent.parent, "then")) return origin
}

function scheduler(ck, loop) {
  if (!loop?.body || !ts.isBlock(loop.body)) return
  const decl = ts.isFunctionDeclaration(loop) ? loop : loop.parent
  if (decl !== loop && (!ts.isVariableDeclaration(decl) || !(decl.parent.flags & ts.NodeFlags.Const))) return
  const self = symbol(ck, decl.name)
  const last = loop.body.statements.at(-1)
  if (!self || !last || !ts.isExpressionStatement(last)) return
  const expr = unwrap(last.expression)
  const call = assigned(expr) ? unwrap(expr.right) : expr
  if (!ts.isCallExpression(call) || symbol(ck, call.arguments[0]) !== self) return
  if (["requestAnimationFrame", "setTimeout"].includes(globalName(ck, call.expression))) return call
}

function negativeGuard(ck, n, flag) {
  n = unwrap(n)
  if (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken)
    return symbol(ck, unwrap(n.operand)) === flag && n
  if (ts.isBinaryExpression(n) && n.operatorToken.kind === K.AmpersandAmpersandToken)
    return negativeGuard(ck, n.left, flag) || negativeGuard(ck, n.right, flag)
}

// Prove the gate is the same binding at the guard, the start of the job
// and the release. A different finalizer could stop the loop or replace it.
function gate(ck, stmt, finalizer, loop) {
  const block = stmt.parent
  if (!ts.isBlock(block) || block.statements.at(-1) !== stmt) return
  const branch = block.parent
  if (!ts.isIfStatement(branch) || branch.thenStatement !== block || branch.elseStatement) return
  const previous = block.statements.at(-2)
  if (!previous || !ts.isExpressionStatement(previous)) return
  const set = unwrap(previous.expression), clear = singleAction(finalizer)
  if (!assigned(set) || set.right.kind !== K.TrueKeyword || !assigned(clear) || clear.right.kind !== K.FalseKeyword) return
  const flag = symbol(ck, set.left)
  const d = flag?.valueDeclaration
  if (!d || !ts.isVariableDeclaration(d) || d.getStart() >= loop.getStart() ||
      symbol(ck, clear.left) !== flag) return
  const guard = negativeGuard(ck, branch.expression, flag)
  if (guard) return { branch, refs: [guard, set, clear] }
}

module.exports = function retryObservations(L, diff) {
  const edits = parseChanges(diff), ck = L.prog.getTypeChecker(), questions = []
  for (const sf of L.srcs) {
    const file = L.rel(sf.fileName), changed = edits.get(file)
    if (sf.isDeclarationFile || !changed?.size) continue
    L.walk(sf, stmt => {
      if (!ts.isExpressionStatement(stmt)) return
      const expr = unwrap(stmt.expression)
      const release = method(expr, "finally")
      const caught = release ? unwrap(expr.expression.expression) : expr
      if (!method(caught, "catch") || !loggingOnly(ck, caught.arguments[0])) return
      const chain = unwrap(caught.expression.expression)
      const call = method(chain, "then") ? unwrap(chain.expression.expression) : chain
      if (!ts.isCallExpression(call)) return
      const loop = ts.findAncestor(stmt.parent, ts.isFunctionLike)
      const next = scheduler(ck, loop)
      if (!next) return
      const job = captured(ck, call, loop)
      if (!job) return
      const control = release && gate(ck, stmt, expr.arguments[0], loop)
      if (release && !control) return
      if (loop.body.statements.at(-2) !== (control?.branch ?? stmt)) return
      const anchors = [job, call, caught.expression.name, ...(control?.refs ?? []), next]
      const lines = [...new Set(anchors.map(L.line))]
      const ref = i => "repo/" + file + ":" + i
      const sites = lines.filter(i => changed.has(i)).map(i => ({ ref: ref(i) }))
      if (!sites.length) return
      questions.push({
        kind: "失敗後の再利用",
        title: "非同期処理の失敗後に同じ処理を再利用する経路",
        fact: "反復の外で得た処理を呼び、次の実行を予約します。catch 内に復旧処理は見当たりません。" +
          (control ? "finally で実行中のフラグを戻します。" : "") + "（" + compactRefs(lines.map(ref)) + "）",
        ask: "失敗直後の次の実行でも同じ処理を利用できますか。内部状態を破棄し、再初期化する必要がある失敗を区別してください。",
        sites, peers: lines.filter(i => !changed.has(i)).map(ref),
      })
    })
  }
  return questions
}
