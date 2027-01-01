"use strict"

const { ts } = require("../ast-try/lib.cjs")
const { parseChanges, skip } = require("./ts-guards.cjs")
const { compactRefs } = require("./observation-refs.cjs")

// A name tied to one HTML element can become misleading when the same
// component begins choosing between several render targets. Ignore decoration.
const targets = new Set([
  "audio", "video", "img", "picture", "svg", "canvas", "iframe", "embed", "object",
  "input", "button", "select", "textarea", "table", "output", "meter", "progress",
])

function components(sf) {
  const result = new Map()
  for (const stmt of sf.statements) {
    const decls = ts.isVariableStatement(stmt) ? stmt.declarationList.declarations : [stmt]
    for (const d of decls) {
      if (!d.name || !ts.isIdentifier(d.name) || !/^[A-Z]/.test(d.name.text)) continue
      const init = ts.isVariableDeclaration(d) && d.initializer && d.parent.flags & ts.NodeFlags.Const
        ? ts.skipOuterExpressions(d.initializer) : undefined
      const fn = ts.isFunctionDeclaration(d) ? d :
        init && (ts.isArrowFunction(init) || ts.isFunctionExpression(init)) ? init : undefined
      if (!fn) continue
      const key = d.name.text
      result.set(key, !result.has(key) && fn.body ? { name: d.name, body: fn.body } : undefined)
    }
  }
  return result
}

// Only follow explicit return arms. Strip layout wrappers with a single
// child, never descend into the contents of a control or a nested function.
function roots(body) {
  const tags = new Map()
  function add(expr) {
    if (!expr) return
    const node = ts.skipOuterExpressions(expr)
    if (ts.isConditionalExpression(node)) {
      add(node.whenTrue)
      add(node.whenFalse)
      return
    }
    if (ts.isJsxExpression(node)) return add(node.expression)
    if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
      const tag = (ts.isJsxElement(node) ? node.openingElement : node).tagName
      if (!ts.isIdentifier(tag)) return
      if (targets.has(tag.text)) {
        if (!tags.has(tag.text)) tags.set(tag.text, [])
        tags.get(tag.text).push(tag)
        return
      }
      if (!["div", "span"].includes(tag.text)) return
    }
    if (!ts.isJsxFragment(node) && !ts.isJsxElement(node)) return
    const children = node.children.filter(c => !(ts.isJsxText(c) && !c.text.trim()) &&
      !(ts.isJsxExpression(c) && !c.expression))
    if (children.length === 1) add(children[0])
  }
  function visit(n) {
    if (ts.isFunctionLike(n) || ts.isClassLike(n)) return
    if (ts.isReturnStatement(n)) return add(n.expression)
    ts.forEachChild(n, visit)
  }
  if (ts.isBlock(body)) visit(body)
  else add(body)
  return tags
}

module.exports = function renderRoles(L, diff, { before } = {}) {
  const changes = parseChanges(diff)
  const pending = new Map(), checker = L.prog.getTypeChecker()
  const ref = n => "repo/" + L.rel(n.getSourceFile().fileName) + ":" + L.line(n)
  for (const sf of L.srcs) {
    const file = L.rel(sf.fileName), lines = changes.get(file)
    if (!file.endsWith(".tsx") || !lines?.size || sf.parseDiagnostics.length) continue
    let prior
    for (const [name, current] of components(sf)) {
      if (!current) continue
      const now = roots(current.body)
      if (now.size < 2) continue
      if (!prior) {
        const old = before?.(file)
        if (!old || old.parseDiagnostics.length) break
        prior = components(old)
      }
      const match = prior.get(name)
      if (!match) continue
      const previous = roots(match.body)
      if (previous.size !== 1) continue
      const [original] = previous.keys()
      const tokens = name.replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2")
        .replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase().split(/[^a-z]+/)
      if (!now.has(original) || !tokens.includes(original)) continue
      const added = [...now.keys()].filter(k => !tokens.includes(k) && now.get(k).some(t => lines.has(L.line(t))))
      if (!added.length) continue
      const sites = new Set(added.flatMap(k => now.get(k).filter(t => lines.has(L.line(t))).map(ref)))
      const refs = new Set([ref(current.name), ...now.get(original).map(ref), ...sites])
      const symbol = checker.getSymbolAtLocation(current.name)
      if (symbol) pending.set(symbol, { name, original, added, refs, sites, callers: new Set() })
    }
  }

  // Collect usages only after a comparison matched. Resolve aliases by
  // declaration so a same-named control from another module cannot join.
  if (!pending.size) return []
  for (const sf of L.srcs) {
    if (!sf.fileName.endsWith(".tsx") || skip(L.rel(sf.fileName))) continue
    L.walk(sf, node => {
      if (!ts.isJsxOpeningElement(node) && !ts.isJsxSelfClosingElement(node)) return
      const tag = ts.isPropertyAccessExpression(node.tagName) ? node.tagName.name : node.tagName
      if (!ts.isIdentifier(tag) || !/^[A-Z]/.test(tag.text)) return
      let sym = checker.getSymbolAtLocation(tag)
      if (sym?.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym)
      pending.get(sym)?.callers.add(ref(tag))
    })
  }
  return [...pending.values()].map(({ name, original, added, refs, sites, callers }) => {
    const uses = callers.size ? "利用先は " + compactRefs(callers) + " です。" : ""
    return {
      kind: "描画の責務",
      title: name + " の名前と描画範囲",
      fact: "変更前から返している " + original + " に加え、" + added.join("、") +
        " を返す分岐があります（" + compactRefs(refs) + "）。" + uses,
      ask: "部品の名前は追加した描画対象も表しますか。利用先ごとに必要な種類を比べ、分岐を別の部品に分けるべきか確認してください。",
      sites: [...sites].map(ref => ({ ref })),
      peers: [...new Set([...refs, ...callers])].filter(r => !sites.has(r)),
    }
  })
}
