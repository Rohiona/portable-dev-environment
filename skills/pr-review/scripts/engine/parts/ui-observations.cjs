"use strict"

const path = require("node:path")
const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const unwrap = (n) => n && ts.skipOuterExpressions(n)
const skip = (f) =>
  /(^|[./_-])(__)?(tests?|testing|specs?|e2e|mocks?|stories|fixtures?|fake)(__)?([./_-]|$)/i.test(f)

function declaration(checker, node) {
  let symbol = checker.getSymbolAtLocation(node)
  if (symbol?.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol)
  if (symbol?.declarations?.length === 1) return symbol.declarations[0]
}

// A generated message module may be absent from the snapshot. Only fall back
// to the same module + export + member path, never just the function spelling.
function messageKey(checker, call) {
  if (
    ts.isOptionalChain(call) ||
    call.arguments.length > 1 ||
    !call.arguments.every(ts.isStringLiteralLike)
  )
    return
  const args = call.arguments.map((a) => a.text)
  const fn = call.expression
  let root = fn
  const members = []
  while (ts.isPropertyAccessExpression(root)) {
    if (ts.isOptionalChain(root)) return
    members.unshift(root.name.text)
    root = root.expression
  }
  if (!ts.isIdentifier(root)) return
  const target = declaration(checker, fn.name || fn)
  if (
    target &&
    (ts.isVariableDeclaration(target) ||
      ts.isFunctionDeclaration(target) ||
      ts.isPropertyAssignment(target) ||
      (ts.isMethodDeclaration(target) && ts.isObjectLiteralExpression(target.parent)))
  ) {
    return JSON.stringify(["call", target.getSourceFile().fileName, target.pos, args])
  }
  const binding = checker.getSymbolAtLocation(root)?.declarations?.[0]
  if (!binding) return
  if (ts.isImportSpecifier(binding)) members.unshift((binding.propertyName || binding.name).text)
  else if (ts.isImportClause(binding)) members.unshift("default")
  else if (!ts.isNamespaceImport(binding)) return
  const specifier = ts.findAncestor(binding, ts.isImportDeclaration)?.moduleSpecifier.text
  if (!specifier || !members.length) return
  const origin = specifier.startsWith(".")
    ? path.resolve(path.dirname(root.getSourceFile().fileName), specifier)
    : specifier
  return JSON.stringify(["import", origin, members, args])
}

function heading(checker, element) {
  const children = element.children.filter(
    (c) => !(ts.isJsxText(c) && !c.text.trim()) && !(ts.isJsxExpression(c) && !c.expression),
  )
  if (children.length !== 1) return
  const label = children[0]
  const value = ts.isJsxExpression(label) ? unwrap(label.expression) : label
  if (!value) return
  let key
  if (ts.isJsxText(value) || ts.isStringLiteralLike(value)) {
    const text = value.text.trim().replace(/\s+/g, " ")
    if (text) key = JSON.stringify(["text", text])
  } else if (ts.isCallExpression(value)) key = messageKey(checker, value)
  if (key) return { key, label: value, tag: element.openingElement.tagName }
}

function rendered(fn) {
  if (!fn?.body || !ts.isFunctionLike(fn)) return
  if (!ts.isBlock(fn.body)) return unwrap(fn.body)
  const last = fn.body.statements.at(-1)
  if (last && ts.isReturnStatement(last)) return unwrap(last.expression)
}

// Only descend through the JSX children of one return. Props, callback bodies
// and alternative branches do not establish that both headings appear together.
function layout(checker, fn) {
  const headings = [],
    components = []
  function visit(n) {
    if (!n) return
    if (ts.isJsxFragment(n)) return n.children.forEach(visit)
    if (ts.isJsxExpression(n)) return visit(unwrap(n.expression))
    if (!ts.isJsxElement(n) && !ts.isJsxSelfClosingElement(n)) return
    const open = n.openingElement || n
    const name = open.tagName.getText()
    if (/^(button|td|th|option|template|head|title|Button|TableCell|Dialog|Modal)$/.test(name)) return
    for (const a of open.attributes.properties) {
      if (!ts.isJsxAttribute(a)) continue
      if (/^(hidden|aria-hidden|inert)$/.test(a.name.text)) return
      if (a.name.text === "className" && /(^|\s)(hidden|sr-only)(\s|$)/.test(a.initializer?.text || ""))
        return
    }
    if (/^(h[1-6]|Heading|PageHeading|PageTitle(\.Title)?|PageHeader\.Title)$/.test(name) && n.children) {
      const h = heading(checker, n)
      if (h) headings.push(h)
      if (h || name !== "PageTitle") return
    }
    if (/^[A-Z]/.test(name)) components.push(open.tagName)
    n.children?.forEach(visit)
  }
  visit(rendered(fn))
  return { headings, components }
}

function directCall(n) {
  if (!n) return
  if (ts.isExpressionStatement(n) || ts.isReturnStatement(n)) n = n.expression
  n = unwrap(n)
  if (n && (ts.isVoidExpression(n) || ts.isAwaitExpression(n))) n = unwrap(n.expression)
  if (n && ts.isCallExpression(n)) return n
}

// Match notification APIs and their refs. An optional call is evidence of
// the intent to show a notice, not proof that it actually appeared.
function successNotice(call) {
  if (!call) return
  const name = call.expression.getText().replaceAll("?.", ".")
  if (
    !/^(?:\w+\.)*\w*(?:snackbar|toast)\w*(?:\.current)?(?:\.(?:show|open|success|enqueue))?$/i.test(name) ||
    /close|dismiss|hide|clear|remove|reset|loading/i.test(name)
  )
    return
  const markers = [{ text: name, node: call }]
  function message(value) {
    if (ts.isCallExpression(value)) value = value.expression
    if (ts.isPropertyAccessExpression(value)) value = value.name
    if (ts.isIdentifier(value)) markers.push({ text: value.text, node: value })
  }
  for (const a of call.arguments) {
    if (ts.isStringLiteralLike(a) && /^(success|error|warning)$/.test(a.text))
      markers.push({ text: a.text, node: a })
    message(a)
    if (!ts.isObjectLiteralExpression(a)) continue
    for (const prop of a.properties) {
      if (!ts.isPropertyAssignment(prop)) continue
      if (/^(title|message|text|description|content)$/.test(prop.name.text)) message(prop.initializer)
      if (/^(variant|type|severity|status|kind|color)$/.test(prop.name.text)) {
        if (prop.initializer.text !== "success") return
        markers.push({ text: "success", node: prop.initializer })
      }
    }
  }
  if (markers.some((m) => /error|fail|warn|(?:un|not)success/i.test(m.text))) return
  const fn = ts.findAncestor(call, ts.isFunctionLike)
  const handler = fn?.name || fn?.parent?.name
  const marker =
    markers.find((m) => /success|succeeded/i.test(m.text))?.node ||
    (/^(on|handle)Success$/.test(handler?.text) && handler)
  if (marker) return { call, marker }
}

function delayedNavigation(checker, call) {
  if (
    !call ||
    ts.isOptionalChain(call) ||
    !/^(window\.|globalThis\.)?setTimeout$/.test(call.expression.getText())
  )
    return
  if (declaration(checker, call.expression)) return
  const [fn, delay] = call.arguments
  if (!fn?.body || !ts.isFunctionLike(fn) || !delay) return
  let value = unwrap(delay)
  if (ts.isIdentifier(value)) {
    const d = declaration(checker, value)
    if (!d || !ts.isVariableDeclaration(d) || !(d.parent.flags & ts.NodeFlags.Const)) return
    value = unwrap(d.initializer)
  }
  if (!value || !ts.isNumericLiteral(value)) return
  const ms = Number(value.text)
  if (!(Number.isSafeInteger(ms) && ms > 0 && ms <= 2147483647)) return
  const nav = directCall(ts.isBlock(fn.body) ? fn.body.statements[0] : fn.body)
  if (
    nav?.arguments.length &&
    !ts.isOptionalChain(nav) &&
    /^router\.(push|replace)$/.test(nav.expression.getText())
  )
    return { ms, nav, delay, value }
}

module.exports = function uiObservations(L, diffText) {
  const edits = parseChanges(diffText)
  const checker = L.prog.getTypeChecker()
  const file = (n) => L.rel(n.getSourceFile().fileName)
  const ref = (n) => "repo/" + file(n) + ":" + L.line(n)
  const questions = [],
    repeated = new Map(),
    cache = new Map()
  function childHeadings(tag) {
    const d = declaration(checker, tag.name || tag)
    if (!d || skip(file(d))) return []
    if (!cache.has(d)) {
      const fn = ts.isVariableDeclaration(d)
        ? unwrap(d.initializer)
        : ts.isExportAssignment(d)
          ? unwrap(d.expression)
          : d
      cache.set(d, layout(checker, fn).headings)
    }
    return cache.get(d)
  }
  function inspectPage(fn, changed) {
    const { headings, components } = layout(checker, fn)
    for (const h of headings) {
      const site = [h.tag, h.label].find(changed)
      if (!site) continue
      for (const tag of components) {
        if (tag.pos <= h.label.end) continue
        const match = childHeadings(tag).find((c) => c.key === h.key && c.tag !== h.tag)
        if (!match) continue
        const group = repeated.get(match) || { sites: new Set(), headings: new Set(), uses: new Set() }
        group.sites.add(ref(site))
        group.headings.add(ref(h.tag))
        group.headings.add(ref(h.label))
        group.uses.add(ref(tag))
        repeated.set(match, group)
        break
      }
    }
  }
  function inspectBlock(block, changed) {
    let notice
    for (const statement of block.statements) {
      const call = directCall(statement)
      if (notice) {
        const nav = delayedNavigation(checker, call)
        if (nav) {
          const site = [call, nav.delay, nav.nav].find(changed)
          if (site) {
            const evidence = [
              ...new Set([notice.call, notice.marker, call, nav.delay, nav.value, nav.nav].map(ref)),
            ]
            const optional = ts.isOptionalChain(notice.call) ? "（参照先がある場合のみ）" : ""
            questions.push({
              kind: "画面",
              title: "成功通知から画面遷移までの待ち時間",
              fact: `成功通知の呼び出し${optional}に続き、画面遷移のタイマーに ${nav.ms} ミリ秒を指定しています（${evidence.join("、")}）。`,
              ask: "この待ち時間は何のために必要ですか。待つ間に再度操作したり、別の画面に移ったりするとどうなりますか。",
              sites: [{ ref: ref(site) }],
              peers: evidence.filter((r) => r !== ref(site)),
            })
          }
        }
      }
      notice = ts.isExpressionStatement(statement) && successNotice(call)
    }
  }
  for (const source of L.srcs) {
    const lines = edits.get(file(source))
    if (!lines?.size || source.isDeclarationFile || skip(file(source))) continue
    const changed = (n) => lines.has(L.line(n))
    L.walk(source, (n) => {
      if (ts.isFunctionLike(n)) inspectPage(n, changed)
      if (ts.isBlock(n) && ts.findAncestor(n, ts.isFunctionLike)) inspectBlock(n, changed)
    })
  }
  for (const [child, { sites, headings, uses }] of repeated) {
    const labels = [...new Set([ref(child.tag), ref(child.label)])]
    const same = ts.isCallExpression(child.label)
      ? "同じメッセージ関数を呼んでいます"
      : "同じ文言を指定しています"
    questions.push({
      kind: "画面",
      title: "ページと子コンポーネントの見出し",
      fact: `ページの見出し（${[...headings].join("、")}）と、その後に呼び出す子コンポーネント（${[...uses].join("、")}）の見出し（${labels.join("、")}）で${same}。`,
      ask: "同じ画面に同じ見出しが続けて表示されますか。両方を表示する場合、それぞれ何を案内しますか。",
      sites: [...sites].map((ref) => ({ ref })),
      peers: [...new Set([...headings, ...uses, ...labels])].filter((r) => !sites.has(r)),
    })
  }
  return questions
}
