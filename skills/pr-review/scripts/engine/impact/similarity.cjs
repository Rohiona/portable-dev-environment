"use strict"

// Only text, numbers and sets of strings leave a snapshot's extractor.
// Each element describes its own inputs. Nested JSX gets independent sites.
const path = require("node:path")
const ts = require("typescript")
const { line } = require("./context.cjs")
const K = ts.SyntaxKind
const limits = Object.freeze({ nodes: 480, depth: 48, helpers: 3, predicate: 3, guards: 2 })
const weights = { supply: 0.1, shape: 0.22, callbacks: 0.18, effects: 0.18, data: 0.17, api: 0.15 }
const families = Object.keys(weights)
const isElement = (n) => ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n)
const isFunction = (n) =>
  ts.isArrowFunction(n) || ts.isFunctionExpression(n) || ts.isFunctionDeclaration(n) || ts.isMethodDeclaration(n)

function peel(n) {
  while (n && (ts.isParenthesizedExpression(n) || ts.isAsExpression(n) || ts.isTypeAssertionExpression(n) ||
    ts.isNonNullExpression(n) || ts.isSatisfiesExpression(n) || ts.isJsxExpression(n))) n = n.expression
  return n
}

function label(n) {
  if (isFunction(n)) return "fn"
  if (ts.isIdentifier(n)) return "id"
  if (isElement(n) || ts.isJsxFragment(n)) return "jsx"
  if (ts.isBinaryExpression(n)) return "bin" + n.operatorToken.kind
  if (ts.isPrefixUnaryExpression(n) || ts.isPostfixUnaryExpression(n)) return K[n.kind] + n.operator
  const optional = n.questionDotToken ? "?" : ""
  if (ts.isCallExpression(n) || ts.isNewExpression(n))
    return (ts.isCallExpression(n) ? "call" : "new") + optional + "/" + (n.arguments?.length || 0)
  if (ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n))
    return (ts.isPropertyAccessExpression(n) ? "dot" : "index") + optional
  if (ts.isStringLiteralLike(n)) return n.text.length ? "str" : "empty"
  if (ts.isNumericLiteral(n)) return n.text === "0" ? "zero" : "number"
  return K[n.kind]
}

const controls = new Set([
  K.IfStatement, K.ConditionalExpression, K.SwitchStatement, K.CaseClause, K.ReturnStatement,
  K.ThrowStatement, K.TryStatement, K.CatchClause, K.ForStatement, K.ForInStatement, K.ForOfStatement,
  K.DoStatement, K.WhileStatement, K.AwaitExpression, K.YieldExpression, K.DeleteExpression,
  K.PostfixUnaryExpression, K.BreakStatement, K.ContinueStatement,
])
const logical = new Set([K.AmpersandAmpersandToken, K.BarBarToken, K.QuestionQuestionToken])
function effect(n) {
  if (ts.isBinaryExpression(n)) {
    const k = n.operatorToken.kind
    if ((k >= K.FirstAssignment && k <= K.LastAssignment) || logical.has(k)) return label(n)
  }
  if (ts.isPrefixUnaryExpression(n) && [K.PlusPlusToken, K.MinusMinusToken].includes(n.operator)) return label(n)
  if (controls.has(n.kind) || ts.isCallExpression(n) || ts.isNewExpression(n)) return label(n)
}

function predicate(raw, depth = 0) {
  const n = peel(raw)
  if (!n) return "empty"
  if (depth >= limits.predicate) return label(n)
  if (ts.isPrefixUnaryExpression(n)) return label(n) + "(" + predicate(n.operand, depth + 1) + ")"
  if (ts.isBinaryExpression(n))
    return label(n) + "(" + predicate(n.left, depth + 1) + "," + predicate(n.right, depth + 1) + ")"
  return label(n)
}

function guardContext(n) {
  const parts = []
  let child = n
  for (let p = n.parent; p && !isFunction(p) && !isElement(p) && parts.length < limits.guards; p = p.parent) {
    if (ts.isIfStatement(p) && p.expression !== child)
      parts.push((p.thenStatement === child ? "then " : "else ") + predicate(p.expression))
    else if (ts.isConditionalExpression(p) && p.condition !== child)
      parts.push((p.whenTrue === child ? "then " : "else ") + predicate(p.condition))
    else if (ts.isBinaryExpression(p) && p.right === child && logical.has(p.operatorToken.kind))
      parts.push(label(p) + " " + predicate(p.left))
    child = p
  }
  return parts.join(">")
}

function dynamic(n) {
  if (!n || ts.isLiteralExpression(n)) return false
  if ([K.TrueKeyword, K.FalseKeyword, K.NullKeyword].includes(n.kind)) return false
  if (ts.isIdentifier(n) && n.text === "undefined") return false
  return !(ts.isPrefixUnaryExpression(n) && ts.isNumericLiteral(n.operand))
}

// Standard declarations contribute to the API score but cannot link two sites.
const project = (id) => id && !/^lib\/lib\..*\.d\.ts#/.test(id)
function metadata(el, tag, anchor, tokens, checker, api) {
  const props = new Set()
  const calls = new Set()
  for (const token of tokens.api) {
    const id = token.match(/^\w+ call (.*)$/)?.[1]
    if (project(id)) calls.add(id.replace(/@[24]$/, ""))
  }
  let callback = tokens.callbacks.size > 0
  function accept(key, value) {
    const x = peel(value)
    if (!dynamic(x)) return
    props.add(key)
    if (ts.isPropertyAccessExpression(x) || ts.isIdentifier(x)) {
      const id = api(x)
      if (checker.getTypeAtLocation(x).getCallSignatures().length) {
        callback = true
        if (project(id)) calls.add(id)
      }
    }
  }
  for (const a of tag.attributes.properties) {
    if (ts.isJsxSpreadAttribute(a)) accept("*", a.expression)
    else if (a.initializer) accept(a.name.getText(), a.initializer)
  }
  if (ts.isJsxElement(el))
    for (const child of el.children) if (ts.isJsxExpression(child)) accept("children", child.expression)
  const html = ts.isIdentifier(tag.tagName) && /^[a-z]/.test(tag.tagName.text) ? tag.tagName.text : null
  return { owner: !html && project(anchor) ? anchor : null, html, props, calls, callback }
}

function extractor(ctx) {
  const { checker } = ctx
  const cache = new WeakMap()
  // Similarity can use a representative declaration for an overload set.
  // This is a ranking signal only, never a resolved transfer.
  function declaration(n) {
    if (cache.has(n)) return cache.get(n)
    let symbol = checker.getSymbolAtLocation(n)
    if (symbol?.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol)
    const d = symbol?.valueDeclaration || symbol?.declarations?.[0]
    cache.set(n, d)
    return d
  }

  return function vector(el, sf) {
    const tag = ts.isJsxElement(el) ? el.openingElement : el
    const start = sf.getLineAndCharacterOfPosition(el.getStart(sf))
    const site = {
      path: ctx.file(sf), side: ctx.side, tag: tag.tagName.getText(sf),
      line: start.line + 1, column: start.character + 1, openEndLine: line(tag, true), endLine: line(el, true),
      expansions: 0, truncated: false,
    }
    function api(raw) {
      const n = peel(raw)
      if (!n) return
      const d = declaration(ts.isPropertyAccessExpression(n) ? n.name : n)
      if (!d || d.getSourceFile() === sf) return
      const file = d.getSourceFile()
      const loc = ctx.inSnapshot(file) ? ctx.file(file) : "lib/" + path.basename(file.fileName)
      const parts = []
      for (let p = d; p && p !== file; p = p.parent)
        if (p.name && (ts.isIdentifier(p.name) || ts.isStringLiteral(p.name))) parts.push(p.name.text)
      if (parts.length) return loc + "#" + parts.reverse().join(".")
    }

    // Encode multiplicity at 1, 2 and 4 occurrences without allowing one
    // frequently repeated subtree to dominate the vector.
    const tokens = Object.fromEntries(families.map((k) => [k, new Set()]))
    const counts = new Map()
    function add(family, token) {
      const key = family + "|" + token
      const count = (counts.get(key) || 0) + 1
      counts.set(key, count)
      if (count === 1) tokens[family].add(token)
      if (count === 2 || count === 4) tokens[family].add(token + "@" + count)
    }
    const anchor = api(tag.tagName)
    if (anchor) add("api", "tag " + anchor)
    let budget = limits.nodes
    const seen = new Set()
    function follow(n, depth) {
      if (depth >= limits.helpers || !ts.isIdentifier(n)) return
      const d = declaration(n)
      if (!d || d.getSourceFile() !== sf || seen.has(d)) return
      if (isFunction(d) && d.body) return d
      if (ts.isVariableDeclaration(d) && d.initializer) return peel(d.initializer)
    }
    function walk(raw, parents, inFn, depth, ids, role, seq) {
      const n = peel(raw)
      if (!n || ts.isTypeNode(n)) return
      if (ts.isToken(n) && !ts.isIdentifier(n) && !ts.isLiteralExpression(n) &&
          ![K.ThisKeyword, K.TrueKeyword, K.FalseKeyword, K.NullKeyword].includes(n.kind)) return
      if (--budget < 0 || parents.length > limits.depth) {
        site.truncated = true
        return
      }
      const helper = follow(n, depth)
      if (helper && !seen.has(helper)) {
        seen.add(helper)
        site.expansions++
        walk(helper, parents, inFn, depth + 1, ids, role, seq)
        seen.delete(helper)
        return
      }
      const kind = label(n)
      const scope = inFn ? "cb" : "arg"
      const chain = parents.concat(kind)
      const edge = chain.slice(-2).join(">")
      const tri = chain.slice(-3).join(">")
      add("shape", kind)
      add("shape", edge)
      if (chain.length > 2) add("shape", tri)
      if (inFn || isFunction(n)) {
        add("callbacks", edge)
        add("callbacks", tri + "|" + role)
      }
      if (ts.isIdentifier(n) || n.kind === K.ThisKeyword) {
        const sym = ts.isIdentifier(n) && declaration(n)
        const key = sym || n.text || "this"
        if (!ids.has(key)) ids.set(key, ids.size)
        const origin = !sym ? "free" : ts.isParameter(sym) ? "parameter" :
          ts.isBindingElement(sym) ? "binding" : sym.getSourceFile() === sf ? "local" : "import"
        add("data", scope + " " + role + " " + origin)
        add("data", scope + " " + role + " ref" + ids.get(key))
        add("data", tri + " ref" + ids.get(key))
        return
      }
      const action = effect(n)
      if (action) {
        add("effects", scope + " " + action)
        add("effects", scope + " " + tri)
        add("effects", scope + " " + (seq.last || "start") + ">" + action)
        const guards = guardContext(n)
        if (guards) add("effects", scope + " " + guards + ">" + action)
        if (ts.isIfStatement(n) || ts.isConditionalExpression(n))
          add("effects", scope + " " + action + " " + predicate(n.expression || n.condition))
        seq.last = action
      }
      const child = (e, r) => walk(e, chain, inFn, depth, ids, r, seq)
      if (isElement(n) || ts.isJsxFragment(n)) return
      if (isFunction(n)) {
        const async = n.modifiers?.some((x) => x.kind === K.AsyncKeyword) ? "async" : "sync"
        add("callbacks", async + "/" + n.parameters.length)
        let body = n.body
        if (body && ts.isBlock(body) && body.statements.length === 1 && ts.isReturnStatement(body.statements[0]))
          body = body.statements[0].expression
        const localIds = new Map(ids)
        for (const p of n.parameters) localIds.set(p, localIds.size)
        walk(body, chain, true, depth, localIds, "body", {})
        return
      }
      if (ts.isCallExpression(n) || ts.isNewExpression(n)) {
        const id = api(n.expression)
        if (id) add("api", scope + " call " + id)
        child(n.expression, "callee")
        n.arguments?.forEach((arg, i) => child(arg, "arg" + i))
        return
      }
      if (ts.isPropertyAccessExpression(n)) {
        add("data", scope + " " + role + " " + kind)
        return child(n.expression, "receiver")
      }
      if (ts.isElementAccessExpression(n)) {
        child(n.expression, "receiver")
        return child(n.argumentExpression, "key")
      }
      if (ts.isPropertyAssignment(n)) return child(n.initializer, "value")
      if (ts.isVariableDeclaration(n)) return child(n.initializer, "init")
      let i = 0
      ts.forEachChild(n, (c) => { child(c, "child" + i++) })
    }
    function supplied(value, kind) {
      let v = peel(value)
      const visited = new Set()
      for (let i = 0; v && i < limits.helpers; i++) {
        const next = follow(v, i)
        if (!next || visited.has(next)) break
        visited.add(next)
        v = next
      }
      add("supply", kind + " " + (v ? label(v) : "implicit"))
      walk(value, [kind], false, 0, new Map(), "value", {})
    }
    for (const a of tag.attributes.properties) {
      if (ts.isJsxSpreadAttribute(a)) supplied(a.expression, "spread")
      else supplied(a.initializer, "prop")
    }
    if (ts.isJsxElement(el)) {
      for (const c of el.children) {
        if (ts.isJsxText(c)) {
          if (c.text.trim()) add("supply", "text")
        } else if (ts.isJsxExpression(c)) {
          if (c.expression) supplied(c.expression, "child")
        } else add("supply", "jsxChild")
      }
    }
    return { site, tokens, meta: metadata(el, tag, anchor, tokens, checker, api) }
  }
}

// Reuse one overlap counter per query and family, independent of snapshot size.
function scorer(queries) {
  const index = families.map((name) => {
    const postings = new Map()
    queries.forEach((q, i) => {
      for (const key of q.tokens[name]) {
        if (!postings.has(key)) postings.set(key, [])
        postings.get(key).push(i)
      }
    })
    return { name, weight: weights[name], postings, hits: new Uint32Array(queries.length) }
  })
  return function scores(candidate, accept) {
    const change = candidate.site.side === "repo"
    for (const { name, postings, hits } of index) {
      hits.fill(0)
      for (const key of candidate.tokens[name]) {
        const matches = postings.get(key)
        if (matches) for (const i of matches) hits[i]++
      }
    }
    for (let i = 0; i < queries.length; i++) {
      const q = queries[i]
      if (change && q.site.path === candidate.site.path) continue
      let sum = 0, active = 0
      for (const { name, weight, hits } of index) {
        const size = q.tokens[name].size + candidate.tokens[name].size
        if (!size) continue
        active += weight
        sum += weight * 2 * hits[i] / size
      }
      const scale = 0.45 + 0.55 * active
      // Keep the original arithmetic order at the five-decimal rounding boundary.
      const score = Math.round(change ? 1e5 * sum / scale : (sum / scale) * 1e5) / 1e5
      accept(i, score)
    }
  }
}

module.exports = { limits, isElement, extractor, scorer }
