"use strict"

const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const { compactRefs, reactHook } = require("./observation-refs.cjs")
const K = ts.SyntaxKind
const unwrap = (n) => n && ts.skipOuterExpressions(n)
const local = (ck, n) => {
  if (!n || !ts.isIdentifier(n)) return
  const sym = ts.isShorthandPropertyAssignment(n.parent)
    ? ck.getShorthandAssignmentValueSymbol(n.parent) : ck.getSymbolAtLocation(n)
  if (sym?.declarations?.length === 1 && sym.declarations[0].getSourceFile() === n.getSourceFile())
    return sym.declarations[0]
}
function constant(d) {
  if (d && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const) return unwrap(d.initializer)
}

// Type parameters do not restrict the browser's selector. Only inspect
// attribute-only selectors with a concrete field type and a value write.
function checkWrite(ck, assignment, emit) {
  if (assignment.operatorToken.kind !== K.EqualsToken) return
  const left = assignment.left
  if (!ts.isPropertyAccessExpression(left) || left.name.text !== "value") return
  let source = unwrap(left.expression)
  const aliases = new Set()
  while (source && ts.isIdentifier(source)) {
    const d = local(ck, source)
    if (!d || aliases.has(d) || aliases.size >= 12) return
    aliases.add(d)
    source = constant(d)
  }
  if (!source || !ts.isCallExpression(source) || source.arguments.length !== 1) return
  const api = source.expression, type = source.typeArguments?.[0]
  if (!ts.isPropertyAccessExpression(api) || api.name.text !== "querySelector" ||
      !ts.isIdentifier(api.expression) || api.expression.text !== "document" ||
      ck.getSymbolAtLocation(api.expression)?.declarations?.length ||
      !type || !ts.isTypeReferenceNode(type) || !ts.isIdentifier(type.typeName) ||
      ck.getSymbolAtLocation(type.typeName)?.declarations?.length) return
  const tag = { HTMLInputElement: "input", HTMLSelectElement: "select", HTMLTextAreaElement: "textarea" }
  if (!Object.hasOwn(tag, type.typeName.text)) return
  const arg = unwrap(source.arguments[0])
  const selector = ts.isStringLiteralLike(arg) ? arg.text :
    ts.isTemplateExpression(arg) ? arg.head.text + arg.templateSpans.map(s => "_" + s.literal.text).join("") : ""
  if (!/^\s*\[[^\[\]]+\]\s*$/.test(selector)) return
  // Don't suggest a missing restriction when a branch already inspects the element.
  let guarded = false
  function inspect(n) {
    if (guarded) return
    if (ts.isBinaryExpression(n) && n.operatorToken.kind === K.InstanceOfKeyword &&
        aliases.has(local(ck, unwrap(n.left)))) guarded = true
    if (ts.isPropertyAccessExpression(n) && ["matches", "tagName", "nodeName", "localName"].includes(n.name.text) &&
        aliases.has(local(ck, unwrap(n.expression)))) guarded = true
    ts.forEachChild(n, inspect)
  }
  for (let p = assignment.parent; p && !ts.isFunctionLike(p); p = p.parent) {
    if (ts.isIfStatement(p)) inspect(p.expression)
    if (ts.isBlock(p)) {
      for (const stmt of p.statements) {
        if (stmt.end >= assignment.end) break
        if (ts.isIfStatement(stmt)) inspect(stmt.expression)
      }
    }
    if (guarded) return
  }
  emit("書込先の要素", "属性で検索して値を書き込む要素",
    "要素の型は " + type.typeName.text + " ですが、検索条件には属性だけを指定し、最初の一致に書き込みます",
    "同じ属性を持つ別の種類の要素が先にある場合も、意図した欄に書き込めますか。" +
      tag[type.typeName.text] + " に検索対象を限定する必要がありますか。", [source, arg, left])
}

// Compare two decisions on the very same native control. Follow the
// event value through local constants, a setter and its effect dependency.
function handler(ck, attr) {
  const x = attr.initializer
  if (!x || !ts.isJsxExpression(x)) return
  const fn = constant(local(ck, unwrap(x.expression)))
  if (fn && (ts.isArrowFunction(fn) || ts.isFunctionExpression(fn)) && fn.parameters.length) return fn
}

function inputValue(ck, n, fn) {
  n = unwrap(n)
  if (ts.isIdentifier(n)) n = constant(local(ck, n))
  if (!n || !ts.isPropertyAccessExpression(n) || n.name.text !== "value") return false
  const field = n.expression
  return ts.isPropertyAccessExpression(field) && ["currentTarget", "target"].includes(field.name.text) &&
    local(ck, field.expression) === fn.parameters[0]
}

function callsIn(fn) {
  const calls = []
  function visit(n) {
    if (ts.isFunctionLike(n)) return
    if (ts.isCallExpression(n)) calls.push(n)
    ts.forEachChild(n, visit)
  }
  visit(fn.body)
  return calls
}

function changeState(ck, fn) {
  for (const call of callsIn(fn)) {
    if (call.arguments.length !== 1 || !inputValue(ck, call.arguments[0], fn)) continue
    const set = local(ck, call.expression)
    if (!set || !ts.isBindingElement(set) || !ts.isArrayBindingPattern(set.parent) ||
        set !== set.parent.elements[1]) continue
    const hook = constant(set.parent.parent)
    if (hook && ts.isCallExpression(hook) && reactHook(ck, hook.expression) === "useState")
      return { state: set.parent.elements[0], call }
  }
}

function blurCheck(ck, fn) {
  // A validator consumes the input and its return value is passed on.
  for (const call of callsIn(fn)) {
    const expr = unwrap(call.arguments[0])
    const value = expr && ts.isIdentifier(expr) ? constant(local(ck, expr)) : expr
    if (!value || !ts.isCallExpression(value) || !ts.isIdentifier(value.expression)) continue
    if (!local(ck, value.expression)) continue
    for (const arg of value.arguments) {
      if (inputValue(ck, arg, fn)) return value
      if (!ts.isObjectLiteralExpression(arg)) continue
      for (const prop of arg.properties) {
        const key = ts.isShorthandPropertyAssignment(prop) ? prop.name :
          ts.isPropertyAssignment(prop) && prop.initializer
        if (key && inputValue(ck, key, fn)) return value
      }
    }
  }
}

// A regular-expression rejection immediately before passing the same
// value to the next operation. Do not infer what a different guard does.
function gated(ck, effect, state, validator) {
  const [fn, deps] = effect.arguments
  if (!fn || !deps || !ts.isArrayLiteralExpression(deps) || !deps.elements.some(e => local(ck, e) === state)) return
  if (!(ts.isArrowFunction(fn) || ts.isFunctionExpression(fn)) || !ts.isBlock(fn.body)) return
  if (callsIn(fn).some(c => local(ck, c.expression) === validator)) return
  const stmts = fn.body.statements
  for (let i = 0; i + 1 < stmts.length; i++) {
    const branch = stmts[i], next = stmts[i + 1]
    if (!ts.isIfStatement(branch) || branch.elseStatement || !ts.isReturnStatement(branch.thenStatement) ||
        !ts.isExpressionStatement(next) || !ts.isCallExpression(next.expression)) continue
    const condition = unwrap(branch.expression)
    if (!ts.isPrefixUnaryExpression(condition) || condition.operator !== K.ExclamationToken) continue
    const check = unwrap(condition.operand)
    if (!ts.isCallExpression(check) || check.arguments.length !== 1 || !ts.isPropertyAccessExpression(check.expression) ||
        check.expression.name.text !== "test" || check.expression.expression.kind !== K.RegularExpressionLiteral) continue
    const value = local(ck, check.arguments[0])
    if (!value || !next.expression.arguments.some(arg => local(ck, arg) === value)) continue
    let source = constant(value)
    while (source && ts.isCallExpression(source) && ts.isPropertyAccessExpression(source.expression) &&
           ["trim", "replace", "replaceAll"].includes(source.expression.name.text)) source = unwrap(source.expression.expression)
    if (value === state || local(ck, source) === state) return [check, next.expression]
  }
}

function validation(ck, element, emit) {
  if (!["input", "textarea"].includes(element.tagName.getText())) return
  const attrs = element.attributes.properties
  if (attrs.some(ts.isJsxSpreadAttribute)) return
  const change = attrs.find(a => a.name.text === "onChange")
  const blur = attrs.find(a => a.name.text === "onBlur")
  if (!change || !blur) return
  const first = handler(ck, change), second = handler(ck, blur)
  const state = first && changeState(ck, first), check = second && blurCheck(ck, second)
  const component = ts.findAncestor(element.parent, ts.isFunctionLike)
  if (!state || !check || !component || !ts.isBlock(component.body)) return
  for (const s of component.body.statements) {
    if (!ts.isExpressionStatement(s) || !ts.isCallExpression(s.expression)) continue
    const call = s.expression
    if (!ts.isIdentifier(call.expression) || !/^use(?:[A-Z]\w*)?Effect$/.test(call.expression.text)) continue
    const pair = gated(ck, call, state.state, local(ck, check.expression))
    if (!pair) continue
    const label = check.expression.text.length <= 50 ? check.expression.text : "同じ検証関数"
    emit("入力検証", "同じ欄の入力中とフォーカスを外したときの判定",
      "入力中は正規表現で次の処理に進むかを決め、欄を離れると関数の戻り値を別の処理に渡しています",
      "入力中の処理を始める前にも " + label + " を通す必要がありますか。形式だけ合う値を両方に渡し、結果を比べてください。",
      [...pair, state.call, check])
  }
}

module.exports = function inputPaths(L, diff) {
  const ck = L.prog.getTypeChecker(), edits = parseChanges(diff)
  const out = []
  for (const sf of L.srcs) {
    const file = L.rel(sf.fileName), changed = edits.get(file)
    if (!changed?.size || sf.isDeclarationFile || sf.parseDiagnostics.length) continue
    const ref = (n) => "repo/" + file + ":" + L.line(n)
    const seen = new Set()
    function emit(kind, title, fact, ask, nodes) {
      const sites = [...new Set(nodes.filter(n => changed.has(L.line(n))).map(ref))]
      if (!sites.length) return
      const refs = [...new Set(nodes.map(ref))]
      const key = kind + ":" + refs.join("|")
      if (seen.has(key)) return
      seen.add(key)
      out.push({ kind, title, fact: fact + "（" + compactRefs(refs) + "）。", ask,
        sites: sites.map(ref => ({ ref })), peers: refs.filter(r => !sites.includes(r)) })
    }
    L.walk(sf, n => {
      if (ts.isBinaryExpression(n)) checkWrite(ck, n, emit)
      if (ts.isJsxSelfClosingElement(n) || ts.isJsxOpeningElement(n)) validation(ck, n, emit)
    })
  }
  return out
}
