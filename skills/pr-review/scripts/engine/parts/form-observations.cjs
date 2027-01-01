"use strict"

const path = require("node:path")
const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const fields = ["input", "textarea", "select"]
const skip = /(^|[./_-])(__)?(tests?|testing|specs?|e2e|mocks?|stories|fixtures?|fake)(__)?([./_-]|$)/i

function groups(rows, key) {
  const result = new Map()
  for (const row of rows) {
    const k = key(row)
    if (!result.has(k)) result.set(k, [])
    result.get(k).push(row)
  }
  return result.values()
}

// The previous snapshot has no checker. Keep a stable import key as well as
// using the current declaration when the module is available in the program.
function imports(sf, file) {
  const names = new Map()
  for (const stmt of sf.statements) {
    if (!ts.isImportDeclaration(stmt) || !stmt.importClause || stmt.importClause.isTypeOnly) continue
    const spec = stmt.moduleSpecifier.text
    if (!spec) continue
    const origin = spec.startsWith(".") ? ["relative", path.join(path.dirname(file), spec)] : ["module", spec]
    const add = (decl, exported) =>
      names.set(decl.name.text, { decl, key: JSON.stringify([origin, exported]) })
    const clause = stmt.importClause
    if (clause.name) add(clause, "default")
    for (const item of clause.namedBindings?.elements || []) {
      if (!item.isTypeOnly) add(item, (item.propertyName || item.name).text)
    }
  }
  return names
}

function attributes(node) {
  const attrs = new Map()
  for (const a of node.attributes.properties) {
    if (!ts.isJsxAttribute(a) || attrs.has(a.name.getText())) return
    attrs.set(a.name.getText(), a)
  }
  return attrs
}

function elements(L, top, names, checker) {
  const controls = [], inputs = []
  L.walk(top, (node) => {
    if (!ts.isJsxOpeningElement(node) && !ts.isJsxSelfClosingElement(node)) return
    if (!ts.isIdentifier(node.tagName)) return
    const tag = node.tagName.text, attrs = attributes(node)
    if (fields.includes(tag)) {
      // Count ambiguous elements, too. A second input with a spread still
      // prevents us from identifying the corresponding input in another form.
      inputs.push({ tag, node, attrs })
      return
    }
    const imported = names.get(tag)
    if (!imported || !attrs?.has("onChange")) return
    const value = attrs.get("value") || attrs.get("checked")
    if (!value?.initializer) return
    let id = imported.key
    if (checker) {
      const symbol = checker.getSymbolAtLocation(node.tagName)
      if (symbol?.declarations?.length !== 1 || symbol.declarations[0] !== imported.decl) return
      const target = checker.getAliasedSymbol(symbol)
      if (target.declarations?.length === 1) id = target.declarations[0]
    }
    const binding = value.initializer.getText()
    controls.push({ top, node, id, key: imported.key, binding, field: value.name.text, disabled: attrs.get("disabled") })
  })
  return { top, controls, inputs }
}

// Only compare direct render paths. A nested callback, another condition
// or an unknown branch cannot establish that a visibility check was removed.
function visibility(node) {
  let guard = null
  for (let child = node, n = child.parent; n; child = n, n = n.parent) {
    if (ts.isFunctionLike(n)) {
      if (!ts.findAncestor(n.parent, ts.isFunctionLike)) return guard
      return
    }
    if (ts.isBinaryExpression(n)) {
      if (guard || n.right !== child || n.operatorToken.kind !== ts.SyntaxKind.AmpersandAmpersandToken) return
      guard = ts.skipOuterExpressions(n.left)
    } else if (ts.isConditionalExpression(n)) {
      const hidden = ts.skipOuterExpressions(n.whenFalse)
      if (guard || n.whenTrue !== child || ![ts.SyntaxKind.NullKeyword, ts.SyntaxKind.FalseKeyword].includes(hidden.kind))
        return
      guard = ts.skipOuterExpressions(n.condition)
    } else if (ts.isCallExpression(n) || ts.isIfStatement(n) || ts.isCaseBlock(n) || ts.isJsxAttribute(n)) return
  }
}

function counterpart(controls, x, prior) {
  const matches = controls.filter(c =>
    (prior ? c.key === x.key : c.id === x.id) && c.field === x.field && c.binding === x.binding)
  if (matches.length === 1) return matches[0]
}

function unique(form, tag) {
  const matches = form.inputs.filter((f) => f.tag === tag)
  if (matches.length === 1 && matches[0].attrs) return matches[0]
}

function forwarded(checker, attr) {
  const init = attr.initializer
  const expr = init && ts.isJsxExpression(init) && init.expression
  if (!expr || !ts.isIdentifier(expr)) return false
  const d = checker.getSymbolAtLocation(expr)?.valueDeclaration
  if (!d || !ts.isBindingElement(d) || d.dotDotDotToken || !ts.isObjectBindingPattern(d.parent)) return false
  const param = d.parent.parent
  return ts.isParameter(param) && param.parent.parameters[0] === param &&
    !ts.findAncestor(param.parent.parent, ts.isFunctionLike)
}

function history(prior, { key, binding }) {
  if (!prior) return ""
  const previous = prior.controls.filter((x) => x.key === key && x.binding === binding)
  if (!previous.length) return ""
  return previous.some((x) => !x.disabled)
    ? "変更前にも同じ値を渡す欄に disabled の指定がない箇所がありました。"
    : "変更前は同じ値を渡す欄に disabled の指定がありました。"
}

module.exports = function formObservations(L, diff, { likePairs = [], before } = {}) {
  const edits = parseChanges(diff)
  const file = (node) => L.rel(node.getSourceFile().fileName)
  const ref = (node) => `repo/${file(node)}:${L.line(node)}`
  const checker = L.prog.getTypeChecker()
  const questions = [], similar = new Map(), cache = new Map(), names = new Map()
  function rows(top, f, previous = false) {
    const sf = top.getSourceFile()
    if (!names.has(sf)) names.set(sf, imports(sf, f))
    if (!cache.has(top)) cache.set(top, elements(L, top, names.get(sf), previous ? undefined : checker))
    return cache.get(top)
  }
  function compareControls(now, prior, peers, changed) {
    const controls = [now, ...peers].flatMap((p) => p.controls)
    for (const group of groups(controls, (x) => x.id)) {
      const examples = group.filter((x) => x.disabled)
      if (examples.length < 2 || new Set(examples.map((x) => x.disabled.initializer?.getText())).size !== 1)
        continue
      const condition = examples[0].disabled.initializer?.getText()
      if (/^\{\s*(false|null|undefined)\s*\}$/.test(condition)) continue
      const simpleGuard = condition?.length <= 66 && /^\{!{0,2}[\w$]+(?:\??\.[\w$]+)*\}$/.test(condition)
      const guard = simpleGuard ? "disabled=" + condition : "同じ disabled の指定"
      const refs = [...new Set(examples.map((x) => ref(x.disabled)))]
      for (const same of groups(group.filter((x) => !x.disabled), (x) => x.binding)) {
        const sites = new Set(), absent = new Set()
        for (const x of same) {
          const edit = x.top === now.top && changed(x.node)
          if (edit) sites.add(edit)
          absent.add(edit || ref(x.node))
        }
        if (!sites.size) continue
        const { binding } = same[0]
        const simple = /^\{([\w$]+(?:\??\.[\w$]+)*)(?:\s*\?\?\s*(?:false|true|null))?\}$/.exec(binding)
        const label = simple && simple[1].length <= 64 ? simple[1] + " の" : ""
        questions.push({
          kind: "設定欄",
          title: `${label}設定欄の disabled 指定`,
          fact: "この欄（" + [...absent].join("、") + "）に disabled の指定がありません。" +
            "同じ部品のほかの " + examples.length + " か所には " + guard + " があります（" +
            refs.join("、") + "）。" + history(prior, same[0]),
          ask: "ほかの欄が無効になるとき、この欄も操作を制限する必要がありますか。親要素や変更処理で制限しているかも確認してください。",
          sites: [...sites].map((ref) => ({ ref })),
          peers: [...new Set([...refs, ...absent])].filter((r) => !sites.has(r)),
        })
      }
    }
  }
  // A control with a resolved declaration can have more callers than
  // the similarity shortlist. Visit all exact matches only when a guard
  // was removed. Keep the shortlist for unresolved imports.
  function visibilityPeers(x, guard, peers) {
    if (typeof x.id === "string") return peers
    const matches = []
    for (const sf of L.srcs) {
      const f = L.rel(sf.fileName)
      if (!f.endsWith(".tsx") || skip.test(f) || sf.parseDiagnostics.length ||
          !sf.text.includes(x.binding) || !sf.text.includes(guard.getText())) continue
      for (const top of sf.statements) {
        if (top !== x.top && L.isTop(top)) matches.push(rows(top, f))
      }
    }
    return matches
  }
  function compareVisibility(now, prior, peers, changed) {
    for (const x of now.controls) {
      const site = changed(x.node)
      if (!site || visibility(x.node) !== null || counterpart(now.controls, x) !== x) continue
      const label = /^\{([\w$]+(?:\??\.[\w$]+)+)\}$/.exec(x.binding)?.[1]
      if (!label || label.length > 64) continue
      const old = counterpart(prior.controls, x, true)
      const guard = old && visibility(old.node)
      if (!guard || guard.kind === ts.SyntaxKind.TrueKeyword) continue
      const refs = new Set()
      for (const peer of visibilityPeers(x, guard, peers)) {
        const other = counterpart(peer.controls, x)
        const test = other && visibility(other.node)
        if (test && test.getText() === guard.getText()) {
          refs.add(ref(test))
          refs.add(ref(other.node))
        }
      }
      if (!refs.size) continue
      questions.push({
        kind: "表示条件",
        title: label + " の設定欄の表示条件",
        fact: "この欄（" + site + "）では変更前の JSX の表示条件（before/" + file(x.node) + ":" + L.line(guard) +
          "）が外れました。同じ部品に同じ設定を渡す別の欄には同じ式が残っています（" + [...refs].join("、") + "）。",
        ask: "もう一方の欄にも同じ変更が必要ですか。変更前の条件に当てはまらない場合に、両方の欄が表示されるべきか確認してください。",
        sites: [{ ref: site }],
        peers: [...refs],
      })
    }
  }
  function compareInputs(now, prior, peers, changed) {
    for (const tag of fields) {
      const a = unique(now, tag), b = unique(prior, tag)
      if (!a || !b) continue
      for (const [name, attr] of a.attrs) {
        const site = changed(attr)
        if (!site || b.attrs.has(name) || !forwarded(checker, attr) || !/^[\w-]{1,64}$/.test(name)) continue
        const missing = peers.map((p) => unique(p, tag)).filter((x) => x && !x.attrs.has(name))
        if (!missing.length) continue
        const refs = [...new Set(missing.map((x) => ref(x.node)))]
        questions.push({
          kind: "入力属性",
          title: `${tag} に渡す ${name} 属性`,
          fact: `引数から受け取った値を ${tag} の ${name} 属性に渡す指定が加わりました（${site}）。` +
            `似た処理の ${tag}（${refs.join("、")}）にはこの属性がありません。`,
          ask: "呼び出し元がこの属性を指定する場面を確認してください。似た入力欄でも同じ動作が必要ですか。",
          sites: [{ ref: site }],
          peers: refs,
        })
      }
    }
  }
  for (const [top, peer] of likePairs) {
    if (peer === top || peer.getSourceFile().parseDiagnostics.length || skip.test(file(peer))) continue
    if (!similar.has(top)) similar.set(top, new Set())
    similar.get(top).add(peer)
  }
  for (const sf of L.srcs) {
    const f = file(sf), lines = edits.get(f)
    if (!lines?.size || !f.endsWith(".tsx") || skip.test(f) || sf.parseDiagnostics.length) continue
    function changed(node) {
      const end = sf.getLineAndCharacterOfPosition(node.end - 1).line + 1
      for (let i = L.line(node); i <= end; i++) if (lines.has(i)) return `repo/${f}:${i}`
    }
    const old = before?.(f)
    const earlier = old && !old.parseDiagnostics.length ? old.statements.filter(L.isTop) : []
    for (const top of sf.statements) {
      if (!L.isTop(top) || !changed(top)) continue
      const now = rows(top, f)
      if (!now.controls.length && !now.inputs.length) continue
      const peers = [...(similar.get(top) || [])].map((p) => rows(p, file(p)))
      const matches = earlier.filter((p) => p.kind === top.kind && L.nameOf(p) === L.nameOf(top))
      const prior = matches.length === 1 && rows(matches[0], f, true)
      if (now.controls.length) compareControls(now, prior, peers, changed)
      if (prior) compareVisibility(now, prior, peers, changed)
      if (prior && peers.length) compareInputs(now, prior, peers, changed)
    }
  }
  return questions
}
