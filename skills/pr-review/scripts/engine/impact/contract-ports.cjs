"use strict"

// A port belongs to one call position, one argument and one field. Reading a
// sibling field, or accepting a field in a type, is not evidence of using it.
const ts = require("typescript")
const { createHash } = require("node:crypto")
const { walk, line, expr, clean } = require("./context.cjs")
const testFile = (name) => /(?:^|\/)__tests__\/|(?:^|[./])(?:spec|test)\.[^.]+$/i.test(name)
const short = (n) => clean(n).slice(0, 180)
const fnName = (fn) => fn.name?.getText() || (ts.isVariableDeclaration(fn.parent) ? fn.parent.name.getText() : "")
const nearest = (n) => ts.findAncestor(n.parent, (a) => ts.isFunctionLike(a) && !!a.body)
const staticName = (n) => n && (ts.isIdentifier(n) || ts.isStringLiteralLike(n)) ? n.text : null

function scanner(ctx) {
  const site = (n) => ({ file:ctx.file(n), line:line(n), end:line(n,true), start:n.getStart() })
  const key = (n) => ctx.file(n) + "@" + n.getStart()
  const executable = (n) => n && ts.isFunctionLike(n) && !!n.body && ctx.local(n)
    && !n.getSourceFile().parseDiagnostics.length
  const byId = new Map(), cache = new Map(), declarations = new Map()
  function register(fn) {
    if (!executable(fn)) return null
    const id = key(fn)
    byId.set(id, fn)
    return id
  }
  function resolve(node, seen = new Set()) {
    if (!node || seen.has(node) || seen.size > 12) return
    seen.add(node)
    const local = ctx.checker.getSymbolAtLocation(node)
    if (local?.flags & ts.SymbolFlags.Alias && ctx.checker.getTypeOnlyAliasDeclaration(local)) return
    const d = ctx.declaration(node)
    if (executable(d)) return d
    if (!d || !ctx.local(d) || !ts.isVariableDeclaration(d) || !(d.parent.flags & ts.NodeFlags.Const)) return
    const init = expr(d.initializer)
    if (executable(init)) return init
    if (init && (ts.isIdentifier(init) || ts.isPropertyAccessExpression(init))) return resolve(init, seen)
  }
  function typeField(node, name) {
    if (!node) return
    if (ts.isParenthesizedTypeNode(node)) return typeField(node.type, name)
    if (ts.isIntersectionTypeNode(node)) {
      for (const child of node.types) {
        const m = typeField(child, name)
        if (m) return m
      }
    }
    if (ts.isTypeLiteralNode(node)) return node.members.find((p) => staticName(p.name) === name)
    return ctx.single(ctx.checker.getTypeAtLocation(node).getProperty(name))
  }
  function expected(fn, p, field, jsx) {
    if (!p) return
    if (field === null) return p
    let decl = typeField(p.type, field)
    if (!decl && jsx && ts.isVariableDeclaration(fn.parent)) {
      const t = fn.parent.type
      if (t && ts.isTypeReferenceNode(t) && /^(?:React\.)?(?:FC|FunctionComponent)$/.test(t.typeName.getText()))
        decl = typeField(t.typeArguments?.[0], field)
    }
    return decl && ctx.local(decl) ? decl : undefined
  }
  function references(fn) {
    if (cache.has(fn)) return cache.get(fn)
    const refs = new Map()
    walk(fn.body, (n) => {
      if (!ts.isIdentifier(n)) return
      const d = ctx.declaration(n)
      if (!d) return
      if (!refs.has(d)) refs.set(d, [])
      refs.get(d).push(n)
    })
    cache.set(fn, refs)
    return refs
  }
  function usage(fn, index, field, jsx) {
    const p = fn.parameters[index]
    if (!p || p.dotDotDotToken) return { state:"unknown", reason:"引数の対応が未解決", uses:[] }
    const decl = expected(fn,p,field,jsx)
    const info = decl ? { declared:site(decl), type:short(decl.type), optional:!!decl.questionToken } : {}
    const reads = references(fn)
    const uses = [], effects = []
    let gap = ""
    function record(n) {
      uses.push(site(n))
      const container = ts.findAncestor(n.parent, (a) => ts.isJsxAttribute(a) || ts.isReturnStatement(a)
        || ts.isCallExpression(a) || ts.isStatement(a) || ts.isFunctionLike(a) || ts.isJsxSpreadAttribute(a))
      if (container && ts.isJsxAttribute(container)) effects.push({site:site(container),field:short(container.name)})
    }
    function bound(d) {
      for (const n of reads.get(d) || []) record(n)
    }
    if (field === null) {
      if (ts.isIdentifier(p.name)) bound(p)
      else gap = "分割した引数"
    } else if (ts.isObjectBindingPattern(p.name)) {
      for (const binding of p.name.elements) {
        const prop = staticName(binding.propertyName || binding.name)
        if (binding.dotDotDotToken) gap = "残余の属性を経由"
        else if (prop === null) gap = "動的な属性"
        else if (prop === field) {
          if (ts.isIdentifier(binding.name)) bound(binding)
          else gap = "入れ子の分割代入"
        }
      }
    } else if (ts.isIdentifier(p.name)) {
      for (const n of reads.get(p) || []) {
        const parent = n.parent
        if (ts.isPropertyAccessExpression(parent) && parent.expression === n) {
          if (parent.name.text === field) record(parent)
        } else if (ts.isElementAccessExpression(parent) && parent.expression === n &&
                   ts.isStringLiteralLike(parent.argumentExpression)) {
          if (parent.argumentExpression.text === field) record(parent)
        } else gap = "別名・展開・動的参照の可能性"
      }
    } else gap = "引数の形が未対応"
    if (ts.isFunctionDeclaration(fn) || ts.isFunctionExpression(fn) || ts.isMethodDeclaration(fn)) {
      if (/\barguments\b/.test(fn.body.getText())) gap = "arguments を経由"
    }
    if (!decl?.type) gap ||= "型宣言が未解決"
    const state = uses.length ? "read" : gap ? "unknown" : "unread"
    return { ...info, state, parameter:site(p), uses, effects, reason:gap }
  }

  const ports = []
  function port(n, fn, index, field, actual, value, uncertain, jsx) {
    if (!fn && !jsx) return
    const role = jsx ? "jsx" : "argument"
    const name = jsx ? short(n.tagName) : short(n.expression)
    const owner = nearest(n)
    const state = fn ? usage(fn,index,field,jsx) : { state:"unknown",reason:"受け側が未解決",uses:[] }
    if (uncertain) Object.assign(state,{state:"unknown",reason:"展開や重複による上書きの可能性"})
    const path = []
    for (let f=owner; f; f=nearest(f)) if (fnName(f)) path.unshift(fnName(f))
    const fingerprint = createHash("sha256").update(value ? value.getText() : "true").digest("hex")
    ports.push({id:key(actual),role,name,field,index,actual:site(actual),entry:site(n),owner:register(owner),
      fingerprint,changed:ctx.hit(n) || !!fn && ctx.hit(fn),
      receiver:register(fn),scope:path,value:value ? short(value) : "true", ...state})
  }
  function invocation(n) {
    const jsx = ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)
    if (!jsx && !ts.isCallExpression(n)) return
    const name = jsx ? n.tagName : n.expression
    if (jsx && ts.isIdentifier(name) && /^[a-z]/.test(name.text)) return
    const fn = resolve(name)
    if (!ctx.hit(n) && !(fn && ctx.hit(fn))) return
    if (jsx) {
      const attrs = n.attributes.properties
      attrs.forEach((a,i) => {
        if (!ts.isJsxAttribute(a) || ["key", "ref"].includes(a.name.getText())) return
        const value = a.initializer
        port(n,fn,0,a.name.getText(),a,value && ts.isJsxExpression(value) ? value.expression : value,
          attrs.slice(i+1).some((later) => ts.isJsxSpreadAttribute(later) ||
            later.name.getText() === a.name.getText()),true)
      })
    } else if (fn) {
      let spread = false
      n.arguments.forEach((arg,index) => {
        spread ||= ts.isSpreadElement(arg)
        const v = expr(arg)
        if (ts.isObjectLiteralExpression(v)) {
          v.properties.forEach((a,i) => {
            const field = staticName(a.name)
            if (!field || !(ts.isPropertyAssignment(a) || ts.isShorthandPropertyAssignment(a))) return
            port(n,fn,index,field,a,a.initializer || a.name,spread ||
              v.properties.slice(i+1).some((later) => !staticName(later.name) || staticName(later.name)===field),false)
          })
        } else port(n,fn,index,null,arg,arg,spread,false)
      })
    }
  }
  for (const sf of ctx.changedSources.values()) {
    if (testFile(ctx.file(sf))) continue
    walk(sf,(n) => {
      if (ts.isFunctionLike(n) && executable(n) && ctx.hit(n)) {
        register(n)
        if (fnName(n)) declarations.set(n, true)
      }
      invocation(n)
    })
  }
  // A consumer may have changed without a change at its caller. Name is
  // never sufficient to link them; the resolved declaration must match.
  if (declarations.size) for (const sf of ctx.program.getSourceFiles()) {
    if (!ctx.local(sf) || ctx.changedSources.has(ctx.file(sf)) || testFile(ctx.file(sf))) continue
    walk(sf,(n) => {
      const jsx = ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)
      if (!jsx && !ts.isCallExpression(n)) return
      const name = jsx ? n.tagName : n.expression
      if (!(ts.isIdentifier(name) || ts.isPropertyAccessExpression(name))) return
      if (declarations.has(resolve(name))) invocation(n)
    })
  }
  return { ports, byId, register, site, key, resolve }
}
module.exports = { scanner, testFile, fnName, nearest }
