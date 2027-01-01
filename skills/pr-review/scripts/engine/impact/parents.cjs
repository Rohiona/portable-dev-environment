"use strict"

const { createHash } = require("node:crypto")
const ts = require("typescript")
const { expr, line, raw, walk } = require("./context.cjs")

const jsx = (n) => n && (ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n))
const opening = (n) => (ts.isJsxElement(n) ? n.openingElement : n)
const meaningful = (n) => !((ts.isJsxText(n) && !n.text.trim()) || (ts.isJsxExpression(n) && !n.expression))
const callable = (n) => n && (ts.isArrowFunction(n) || ts.isFunctionExpression(n) || ts.isFunctionDeclaration(n))

function functionOf(d) {
  const value = d && ts.isVariableDeclaration(d) ? expr(d.initializer) : d
  if (callable(value)) return value
}

// Excerpts are for display only. Never compare identifiers or declarations by excerpt.
function excerpt(node, out, flag = "truncated") {
  const start = node.getStart()
  if (node.end - start <= 512) return raw(node)
  out[flag] = true
  return node.getSourceFile().text.slice(start, start + 511).replace(/[\uD800-\uDBFF]$/, "") + "…"
}

function traceParents(ctx, selected) {
  if (!(selected instanceof Map)) throw Error("Expected selected JSX sites")
  const nodes = {}, locations = {}, records = new Map(), hashes = new Map()
  // Rest forwarding may fan out at each level. Fail the whole index on exhaustion,
  // so a partial search is never reported as the absence of a relationship.
  let work = 2_000_000, remaining = 16 * 1024 * 1024
  function charge(count = 1) {
    work -= count
    if (work < 0) throw Error("JSX parent traversal limit exceeded")
  }
  function account(value) {
    remaining -= Buffer.byteLength(JSON.stringify(value))
    if (remaining < 0) throw Error("JSX parent evidence limit exceeded")
  }
  function position(n) {
    const sf = n.getSourceFile()
    const at = sf.getLineAndCharacterOfPosition(n.getStart(sf))
    return { side: ctx.side, path: ctx.file(n), line: at.line + 1, column: at.character + 1 }
  }
  function declaration(n) {
    const d = ctx.declaration(n)
    if (!ctx.inSnapshot(d)) return null
    if (d.getSourceFile().parseDiagnostics.length) throw Error("Unparsed JSX declaration source")
    return d
  }
  // Cross-revision identity requires the same declaration in identical source.
  function identity(d) {
    if (!d) return null
    const sf = d.getSourceFile()
    if (!hashes.has(sf)) hashes.set(sf, createHash("sha256").update(sf.text).digest("hex"))
    return [ctx.file(d), hashes.get(sf), d.getStart(sf)].join("#")
  }
  function handler(value) {
    const seen = new Set()
    while (value && ts.isIdentifier(value)) {
      charge()
      const d = declaration(value)
      if (!d || d.getSourceFile() !== value.getSourceFile() || seen.has(d)) return
      if (functionOf(d)) return d
      if (!ts.isVariableDeclaration(d) || !(d.parent.flags & ts.NodeFlags.Const)) return
      seen.add(d)
      value = expr(d.initializer)
    }
  }
  function overridden(attr, prop) {
    const attrs = attr.parent.properties
    for (let i = attrs.length - 1; attrs[i] !== attr; i--) {
      charge()
      if (ts.isJsxSpreadAttribute(attrs[i]) || raw(attrs[i].name) === prop) return true
    }
    return false
  }
  function callbacks(element) {
    const result = []
    for (const attr of opening(element).attributes.properties) {
      charge()
      if (!ts.isJsxAttribute(attr) || !attr.initializer || !ts.isJsxExpression(attr.initializer)) continue
      const prop = raw(attr.name)
      if (overridden(attr, prop)) continue
      function register(value, mode) {
        const d = handler(value)
        if (!d) return
        const info = {
          prop, site: position(attr), mode, fn: raw(d.name), declaration: position(d),
          start: d.getStart(), endLine: line(d, true),
        }
        account(info)
        result.push({ attr, d, info })
      }
      const value = expr(attr.initializer.expression)
      register(value, "value")
      if (callable(value)) {
        walk(value.body, (m) => {
          charge()
          if (ts.isFunctionLike(m) || jsx(m)) return false
          if (ts.isCallExpression(m)) register(expr(m.expression), "call")
        })
      }
    }
    return result
  }
  function evidence({ attr, d, info }) {
    const out = { ...info }
    out.supply = excerpt(attr, out, "supplyTruncated")
    out.definition = excerpt(d, out, "definitionTruncated")
    return out
  }
  function invocation(call, fn) {
    const hop = { type: "call", at: position(call), guards: [] }
    hop.code = excerpt(call, hop)
    charge(call.arguments.length)
    hop.args = call.arguments.map((arg) => excerpt(arg, hop))
    for (let a = call.parent; a && a !== fn; a = a.parent) {
      charge()
      if (ts.isIfStatement(a)) hop.guards.push(excerpt(a.expression, hop))
      if (ts.isBinaryExpression(a) && a.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken)
        hop.guards.push(excerpt(a.left, hop))
      if (ts.isBlock(a)) {
        for (const stmt of a.statements) {
          charge()
          if (stmt.end >= call.getStart()) break
          if (ts.isIfStatement(stmt) && !stmt.elseStatement && ts.isReturnStatement(stmt.thenStatement))
            hop.guards.push("!(" + excerpt(stmt.expression, hop) + ")")
        }
      }
    }
    return hop
  }
  // Trace only a destructured prop, or the unchanged rest binding passed to another component.
  function uses(owner, prop) {
    const trails = [], active = new Set()
    function follow(d, prefix) {
      const fn = functionOf(d)
      if (!fn?.body || active.has(d) || active.size >= 8) return
      const arg = fn.parameters[0]
      if (!arg || !ts.isObjectBindingPattern(arg.name)) return
      const fields = arg.name.elements
      charge(fields.length)
      const field = fields.find((f) => !f.dotDotDotToken && raw(f.propertyName || f.name) === prop)
      const binding = field || fields.find((f) => f.dotDotDotToken)
      if (!binding || !ts.isIdentifier(binding.name)) return
      active.add(d)
      walk(fn.body, (m) => {
        charge()
        if (field && ts.isCallExpression(m) && declaration(expr(m.expression)) === binding) {
          const trail = [...prefix, invocation(m, fn)]
          account(trail)
          trails.push(trail)
        }
        if (!field && ts.isJsxSpreadAttribute(m) && declaration(expr(m.expression)) === binding) {
          if (overridden(m, prop)) return
          const tag = m.parent.parent.tagName
          const hop = { type: "forward", at: position(m), tag: raw(tag) }
          hop.code = excerpt(m, hop)
          follow(declaration(tag), [...prefix, hop])
        }
      })
      active.delete(d)
    }
    follow(owner, [])
    return trails
  }
  function onlyChild(element) {
    if (!ts.isJsxElement(element)) return
    let found
    for (const child of element.children) {
      charge()
      if (!meaningful(child)) continue
      if (found) return
      found = child
    }
    return found
  }
  function record(element, depth = 0) {
    const cached = records.get(element)
    if (depth + (cached?.height || 0) > 128) throw Error("JSX parent depth limit exceeded")
    if (cached) return cached
    charge()
    const site = position(element)
    const key = site.side + "/" + site.path + ":" + site.line + ":" + site.column
    if (Object.hasOwn(nodes, key)) throw Error("Duplicate JSX parent position")
    const tag = opening(element).tagName
    const owner = declaration(tag)
    const parent = ts.isJsxElement(element.parent) ? element.parent : null
    const above = parent && record(parent, depth + 1)
    const single = above?.only === element
    const handlers = callbacks(element)
    const node = {
      ...site,
      tag: raw(tag),
      owner: identity(owner),
      start: element.getStart(),
      end: element.end,
      parent: above && above.key,
      single,
      handlers: handlers.map((h) => h.info),
      related: [],
    }
    account([key, { ...node, handlers: [] }])
    if (single) {
      for (const child of handlers) {
        for (const outer of above.handlers) {
          charge()
          if (child.d !== outer.d) continue
          const proof = { child: evidence(child), parent: evidence(outer) }
          account(proof)
          proof.use = uses(above.owner, outer.info.prop)
          node.related.push(proof)
        }
      }
    }
    nodes[key] = node
    const entry = { key, owner, handlers, height: above ? above.height + 1 : 0, only: onlyChild(element) }
    records.set(element, entry)
    return entry
  }
  const positions = new Set()
  for (const [id, element] of selected) {
    if (typeof id !== "string" || !id || id === "__proto__" || !jsx(element))
      throw Error("Invalid selected JSX site")
    const sf = element.getSourceFile()
    if (!sf || !ctx.local(element) || ctx.program.getSourceFile(sf.fileName) !== sf || sf.parseDiagnostics.length)
      throw Error("Invalid selected JSX source")
    const { key } = record(element)
    if (positions.has(key)) throw Error("Duplicate selected JSX position")
    account([id, key])
    positions.add(key)
    locations[id] = key
  }
  return { nodes, locations }
}

module.exports = { traceParents }
