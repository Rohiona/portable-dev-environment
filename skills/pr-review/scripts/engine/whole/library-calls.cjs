"use strict"

// Use the scanner's actual call nodes and the compiler's local symbols. In a
// source-only program two absent package implementations can share one aliased
// "unknown" symbol, so never use getAliasedSymbol to identify an import here.
const { isBuiltin } = require("node:module")
const ts = require("typescript")
const { expr, walk } = require("../impact/context.cjs")
const { fn, lineNumbers } = require("./syntax.cjs")

const skip = /(?:^|\/)(?:__tests__|__mocks__|tests?|stories|fixtures)(?:\/|$)|\.(?:spec|test|mock|stories)\.[cm]?[jt]sx?$/i
const packageName = /^(?:@[\w~-][\w.~-]*\/)?[\w~-][\w.~-]*(?:\/[\w$@~+-][\w.$@~+-]*)*$/
const maxUses = 512

function closest(lines, lo, hi, at) {
  let l = 0, r = lines.length
  while (l < r) {
    const m = (l + r) >>> 1
    if (lines[m] < at) l = m + 1
    else r = m
  }
  const a = lines[l - 1], b = lines[l]
  if (a >= lo && a <= hi && (!(b <= hi) || at - a <= b - at)) return a
  if (b >= lo && b <= hi) return b
}

function usesIn(ctx, sf, file, calls, owners, changes, gap, routes, indirect) {
  const line = lineNumbers(sf), { checker } = ctx
  const position = n => line(n.getStart(sf))
  const hit = (n, at) => closest(changes, position(n), line(n.end - 1), at)
  const symbol = n => checker.getSymbolAtLocation(n)
  const writes = new Map(), slots = new Map(), memo = new Map(), ambiguous = new Set()
  const field = n => ts.isPropertyAccessExpression(n) ? n.name.text :
    ts.isElementAccessExpression(n) && ts.isStringLiteralLike(n.argumentExpression) ? n.argumentExpression.text : undefined
  function holder(n) {
    const name = expr(n.expression)
    if (!ts.isIdentifier(name)) return
    const id = symbol(name), d = id?.valueDeclaration
    if (d && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const) return id
  }
  // Track a single allocation even if a closure stores it after declaration
  // and another clears it again on disposal. Multiple producers are ambiguous.
  function write(name, value) {
    if (!name || !value || expr(value).kind === ts.SyntaxKind.NullKeyword) return
    if (ts.isIdentifier(name)) {
      const id = symbol(name)
      if (!id) return
      if (writes.has(id)) {
        const prev = expr(writes.get(id))
        if ((prev && ts.isNewExpression(prev)) || ts.isNewExpression(expr(value))) ambiguous.add(id)
        writes.set(id, null)
      } else writes.set(id, value)
    } else if (field(name)) {
      const id = holder(name), key = field(name)
      if (!id) return
      if (!slots.has(id)) slots.set(id, new Map())
      const assignments = slots.get(id)
      assignments.set(key, assignments.has(key) ? null : value)
    }
  }
  walk(sf, n => {
    if (ts.isVariableDeclaration(n)) write(n.name, n.initializer)
    if (ts.isBinaryExpression(n) && ts.isAssignmentOperator(n.operatorToken.kind))
      write(expr(n.left), n.operatorToken.kind === ts.SyntaxKind.EqualsToken ? n.right : n)
  })

  function imported(literal, exported, commonjs, site) {
    if (!literal || !ts.isStringLiteralLike(literal) || literal.text.length > 512 ||
        !packageName.test(literal.text) || isBuiltin(literal.text) ||
        symbol(literal)?.declarations?.some(d => ts.isSourceFile(d) && ctx.inSnapshot(d))) return
    return {spec: literal.text, exported, commonjs: commonjs || /\.c[jt]s$/.test(file), importSite: site}
  }
  function member(base, name, site) {
    if (!base) return
    if (!name || name.length > 160 || /[\u0000-\u001f\u007f]/.test(name)) {
      gap(file, position(site), "外部メンバー名を特定できません。")
      return
    }
    if (base.exported === "*") return {...base, exported: name}
    if (!base.member) return {...base, member: name}
  }
  function resolve(node, depth = 0) {
    const n = expr(node)
    if (!n) return
    if (depth > 24) {
      gap(file, position(n), "外部依存の別名の探索上限です。")
      return
    }
    if (memo.has(n)) return memo.get(n)
    memo.set(n, undefined)
    const base = lookup(n, child => resolve(child, depth + 1))
    memo.set(n, base)
    return base
  }
  function lookup(n, follow) {
    if (ts.isIdentifier(n)) {
      const id = symbol(n)
      if (id?.declarations?.length !== 1) return
      const d = id.declarations[0]
      if (d.getSourceFile() !== sf) return
      if (ts.isImportSpecifier(d) || ts.isImportClause(d) || ts.isNamespaceImport(d)) {
        const parent = ts.findAncestor(d, ts.isImportDeclaration)
        if (!parent || parent.importClause.isTypeOnly || d.isTypeOnly) return
        const name = ts.isImportClause(d) ? "default" : ts.isNamespaceImport(d) ? "*" : (d.propertyName || d.name).text
        return imported(parent.moduleSpecifier, name, false, parent)
      }
      if (ts.isImportEqualsDeclaration(d) && !d.isTypeOnly && ts.isExternalModuleReference(d.moduleReference))
        return imported(d.moduleReference.expression, "*", true, d)
      if (ts.isBindingElement(d) && !d.dotDotDotToken && !d.initializer && ts.isObjectBindingPattern(d.parent)
          && !writes.has(id))
        return member(follow(d.parent.parent.initializer), (d.propertyName || d.name).text, d)
      if (ts.isVariableDeclaration(d)) {
        if (ambiguous.has(id) && hit(n, position(n))) gap(file, position(n), "生成元の候補が複数あります。")
        return follow(writes.get(id))
      }
    }
    if (ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n)) {
      const slot = field(n), assignments = slots.get(holder(n))
      if (assignments?.has(slot)) return follow(assignments.get(slot))
      return member(follow(n.expression), slot, n)
    }
    if (ts.isNewExpression(n)) {
      const value = follow(n.expression)
      if (value && !value.member && !value.instance && (value.commonjs || value.exported !== "*"))
        return {...value, exported: value.exported === "*" ? "default" : value.exported, instance: n}
    }
    if (ts.isAwaitExpression(n)) return follow(n.expression)
    if (!ts.isCallExpression(n)) return
    const callee = expr(n.expression)
    const requireCall = ts.isIdentifier(callee) && callee.text === "require" && !symbol(callee)?.declarations?.length
    if (!requireCall && callee.kind !== ts.SyntaxKind.ImportKeyword) return
    if (!n.arguments.length || !ts.isStringLiteralLike(n.arguments[0])) {
      if (hit(n, position(n))) gap(file, position(n), "読み込み先が動的です。")
      return
    }
    return imported(n.arguments[0], "*", requireCall, n)
  }

  const candidates = [], anchors = new Map()
  for (const n of calls) {
    const start = n.getStart(sf), stop = n.getEnd(), at = line(start)
    const ref = resolve(n.expression)
    if (!ref) continue
    const construct = ts.isNewExpression(n)
    if (construct && (ref.instance || ref.member) || ref.instance && !ref.member) continue
    if (ref.exported === "*" && !ref.commonjs) continue
    const kind = construct ? "new" : ref.instance ? "instance" : ref.member ? "static" : "call"
    const owner = owners.get(n)
    const own = hit(n, at), changed = own === at
    const near = own || hit(ref.importSite, position(ref.importSite)) || (fn(owner) ? hit(owner, at) : undefined)
    const group = construct ? n : ref.instance
    if (group && near && (!anchors.has(group) || changed)) anchors.set(group, near)
    const use = {
      file, spec: ref.spec, commonjs: ref.commonjs,
      exported: ref.exported === "*" ? "default" : ref.exported,
      member: construct ? "constructor" : ref.member || "",
      kind, line: at, start, stop, changed, near,
    }
    candidates.push({group, use, owner})
  }
  const uses = []
  // An unchanged cleanup callback can consume the exact allocation that
  // changed in a sibling function. Never join clients by variable spelling.
  for (const {group, use, owner} of candidates) {
    use.near ??= anchors.get(group)
    if (use.near) uses.push(use)
    else if (routes.has(owner)) indirect(use, routes.get(owner))
  }
  return uses
}

// Follow exactly one already-resolved CALLS edge. An enclosing declaration
// cannot stand in for the owner of a nested callback or sibling function.
function viaTargets(ctx, byFile, resolve, changes) {
  const routes = new Map()
  if (!resolve) return routes
  for (const [sf, calls] of byFile) {
    if (!calls) continue
    const file = ctx.file(sf), edited = changes.get(file), line = lineNumbers(sf)
    for (const n of calls) {
      if (!ts.isCallExpression(n)) continue
      const start = n.getStart(sf), stop = n.getEnd(), at = line(start)
      const near = closest(edited, at, line(stop - 1), at)
      if (!near) continue
      const nodes = resolve(n.expression)
      if (nodes.length !== 1 || !fn(nodes[0])) continue
      const target = nodes[0], source = target.getSourceFile()
      if (source === sf || source.isDeclarationFile || !ctx.inSnapshot(source) || skip.test(ctx.file(source))) continue
      if (!routes.has(target)) routes.set(target, [])
      routes.get(target).push({near, via: {file, line: at, start, stop}})
    }
  }
  return routes
}

function collect({ctx, calls, owners, resolve}, changes) {
  const byFile = new Map(), gaps = new Set(), uses = []
  function gap(file, line, reason) {
    if (gaps.size < 32) gaps.add(file + ":" + line + "　" + reason)
  }
  for (const n of calls) {
    const sf = n.getSourceFile()
    if (!byFile.has(sf)) {
      const file = ctx.file(sf)
      byFile.set(sf, changes.get(file)?.length && !sf.isDeclarationFile && !skip.test(file) ? [] : null)
    }
    byFile.get(sf)?.push(n)
  }
  const routes = viaTargets(ctx, byFile, resolve, changes)
  if (routes.size) {
    // Changed files already have their own complete call lists. For other
    // files, process only the calls owned by a reached function.
    for (const n of calls) {
      if (!routes.has(owners.get(n))) continue
      const sf = n.getSourceFile()
      if (changes.get(ctx.file(sf))?.length) continue
      if (!byFile.get(sf)) byFile.set(sf, [])
      byFile.get(sf).push(n)
    }
  }

  const extra = []
  let count = 0
  function indirect(use, paths) {
    count += paths.length
    for (const path of paths) {
      if (extra.length >= maxUses) break
      extra.push({...use, changed: false, ...path})
    }
  }
  for (const [sf, group] of byFile) {
    if (!group) continue
    const file = ctx.file(sf)
    const rows = usesIn(ctx, sf, file, group, owners, changes.get(file) || [], gap, routes, indirect)
    for (const row of rows) uses.push(row)
  }
  const omitted = uses.length + count - maxUses
  if (uses.length > maxUses) {
    const score = u => (u.kind === "instance" || u.kind === "new" ? 2 : 0) + Number(u.changed)
    uses.sort((a,b) => score(b) - score(a))
    uses.length = maxUses
  }
  uses.push(...extra.slice(0, maxUses - uses.length))
  if (omitted > 0) gaps.add("外部ライブラリの呼び出しが上限を超えたため、" + omitted + "件は未確認です。")
  uses.sort((a,b) => (a.file < b.file ? -1 : a.file > b.file ? 1 : a.start - b.start || a.stop - b.stop))
  return {uses, gaps: [...gaps]}
}

module.exports = {collect}
