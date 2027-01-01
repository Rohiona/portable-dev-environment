"use strict"
const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const { compactRefs } = require("./observation-refs.cjs")
const unwrap = n => n && ts.skipOuterExpressions(n)
const owner = n => ts.findAncestor(n.parent, ts.isFunctionLike)
const key = n => ts.isVariableDeclaration(n.parent) ? n.parent : n

// A deployment decision is not deducible from a URL. Ask once when an
// edited switch and an edited absolute request are tied to the same option.
function declaration(ck, n) {
  let sym = ck.getSymbolAtLocation(n)
  if (sym?.flags & ts.SymbolFlags.Alias) sym = ck.getAliasedSymbol(sym)
  return sym?.declarations?.length === 1 ? sym.declarations[0] : undefined
}

function member(ck, access) {
  const d = declaration(ck, access.name)
  if (d || !ts.isIdentifier(access.expression)) return d
  // A generic wrapper can be unresolved in the isolated program.
  // Only accept a typed, destructured prop and a unique referenced field.
  const prop = declaration(ck, access.expression)
  if (!prop || !ts.isBindingElement(prop) || !ts.isParameter(prop.parent.parent)) return
  const fn = prop.parent.parent.parent
  if (!ts.isArrowFunction(fn) && !ts.isFunctionExpression(fn)) return
  const type = key(fn).type
  if (!type || !ts.isTypeReferenceNode(type) || type.typeArguments?.length !== 1) return
  const props = type.typeArguments[0]
  if (!ts.isTypeLiteralNode(props)) return
  const name = prop.propertyName || prop.name
  const slot = props.members.find(p => p.name?.text === name.text)
  if (!slot?.type || !ts.isTypeReferenceNode(slot.type) || slot.type.typeArguments?.length !== 1) return
  const model = slot.type.typeArguments[0]
  if (!ts.isTypeReferenceNode(model)) return
  const fields = ck.getTypeAtLocation(model).getProperty(access.name.text)?.declarations
  if (fields?.length === 1) return fields[0]
}

function request(ck, n) {
  if (!ts.isIdentifier(n.expression) || n.expression.text !== "fetch" ||
      ck.getSymbolAtLocation(n.expression)?.declarations?.length) return false
  const url = n.arguments[0]
  if (!url) return false
  const start = ts.isTemplateExpression(url) ? url.head.text : ts.isStringLiteralLike(url) && url.text
  return !!start && /^https?:\/\/[^/?#\s]+\//.test(start)
}

function guard(ck, call) {
  const cb = owner(call), hook = cb?.parent
  if (!hook || !ts.isCallExpression(hook) || hook.arguments[0] !== cb ||
      !ts.isIdentifier(hook.expression) || !/^use(?:[A-Z]\w*)?Effect$/.test(hook.expression.text) ||
      !ts.isBlock(cb.body) || !ts.isExpressionStatement(call.parent) || call.parent.parent !== cb.body) return
  const component = owner(cb)
  if (!component || !ts.isFunctionLike(component)) return
  for (const s of cb.body.statements) {
    if (s.pos >= call.pos) break
    if (!ts.isIfStatement(s) || !ts.isReturnStatement(s.thenStatement) || s.elseStatement) continue
    const test = unwrap(s.expression)
    if (!ts.isPrefixUnaryExpression(test) || test.operator !== ts.SyntaxKind.ExclamationToken ||
        !ts.isIdentifier(test.operand)) continue
    const prop = declaration(ck, test.operand)
    if (!prop || !ts.isBindingElement(prop) || !ts.isObjectBindingPattern(prop.parent) ||
        prop.parent.parent !== component.parameters[0]) continue
    return { component: key(component), name: (prop.propertyName || prop.name).text, s }
  }
}

module.exports = function integrations(L, diff) {
  const ck = L.prog.getTypeChecker(), edits = parseChanges(diff)
  const file = n => L.rel(n.getSourceFile().fileName)
  const changed = n => edits.get(file(n))?.has(L.line(n))
  const bindings = [], helpers = new Map(), calls = [], switches = new Map()
  for (const sf of L.srcs) {
    if (!file(sf).endsWith(".tsx") || !edits.get(file(sf))?.size || sf.parseDiagnostics.length) continue
    L.walk(sf, n => {
      if (ts.isCallExpression(n)) {
        if (changed(n) && request(ck, n)) {
          const fn = owner(n)
          if (fn) {
            const handler = key(fn)
            if (!helpers.has(handler)) helpers.set(handler, [])
            helpers.get(handler).push(n)
          }
        } else if (ts.isIdentifier(n.expression) && ts.isExpressionStatement(n.parent)) calls.push(n)
      }
      if (!ts.isJsxAttribute(n) || !changed(n) || !n.initializer || !ts.isJsxExpression(n.initializer)) return
      const props = n.parent.properties
      if (props.slice(props.indexOf(n) + 1).some(p => ts.isJsxSpreadAttribute(p) || p.name.text === n.name.text)) return
      let x = unwrap(n.initializer.expression)
      if (!x) return
      const control = n.name.text === "checked" && props.some(p => ts.isJsxAttribute(p) && p.name.text === "onChange")
      if (control && ts.isBinaryExpression(x) && x.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken)
        x = unwrap(x.left)
      if (!ts.isPropertyAccessExpression(x)) return
      const field = member(ck, x)
      if (!field || !ts.isPropertySignature(field) || field.type?.kind !== ts.SyntaxKind.BooleanKeyword) return
      if (control) {
        if (!switches.has(field)) switches.set(field, [])
        switches.get(field).push(n)
      } else bindings.push({ field, attr: n, component: declaration(ck, n.parent.parent.tagName) })
    })
  }
  const group = new Map()
  for (const call of calls) {
    const sends = helpers.get(declaration(ck, call.expression))
    if (!sends) continue
    const route = guard(ck, call)
    if (!route) continue
    for (const { field, attr, component } of bindings) {
      if (component !== route.component || attr.name.text !== route.name || !switches.has(field)) continue
      if (!group.has(field)) group.set(field, new Set([field, ...switches.get(field)]))
      const refs = group.get(field)
      for (const node of [attr, route.s, call, ...sends]) refs.add(node)
    }
  }
  return [...group.values()].flatMap(nodes => {
    const ref = n => "repo/" + file(n) + ":" + L.line(n)
    const refs = [...new Set([...nodes].map(ref))]
    const sites = [...new Set([...nodes].filter(changed).map(ref))]
    const locations = { sites: sites.map(ref => ({ ref })), peers: refs.filter(r => !sites.includes(r)) }
    // A change in the release policy says nothing about the service's
    // lifetime. Give each decision its own ID and allow "unknown" on either.
    return [{
      kind: "提供範囲", title: "通信を有効にする設定の提供範囲",
      fact: "設定欄と、その設定に応じて通信を開始する経路に変更があります（" + compactRefs(refs) + "）。",
      ask: "提供範囲を限定する合意はありますか。必要なら設定欄の表示と機能フラグを照合し、合意が不明なら未確認に残してください。",
      ...locations,
    }, {
      kind: "接続先の運用", title: "設定で有効になる接続先の利用期間",
      fact: "設定を有効にした場合の処理に、絶対 URL へのリクエストがあります（" + compactRefs(refs) + "）。",
      ask: "接続先の利用期間は決まっていますか。暫定利用なら、移行予定をコメントや課題に残す必要がありますか。根拠がなければ未確認に残してください。",
      ...locations,
    }]
  })
}
