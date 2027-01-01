"use strict"
// Build per-revision dependencies independent of changed lines.
const crypto = require("node:crypto")
const ts = require("typescript"),
  K = ts.SyntaxKind
const { enumerate } = require("./transfers.cjs")
const { walk, expr, raw } = require("./context.cjs")
const hash = (x) => crypto.createHash("sha256").update(JSON.stringify(x)).digest("hex").slice(0, 24)
const label = (n) => raw(n).replace(/\s+/g, " ").slice(0, 94)
const fun = (n) => !!n && ts.isFunctionLike(n) && n.body
const invoke = (n) => ts.isCallExpression(n) || ts.isNewExpression(n)
const attr = (n) => ts.isJsxAttribute(n) || ts.isJsxSpreadAttribute(n)
const tag = (n) => !!n && (ts.isJsxSelfClosingElement(n) || ts.isJsxOpeningElement(n))
const isConst = (d) => d && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const
const add = (m, k, v) => {
  if (!m.has(k)) m.set(k, [])
  m.get(k).push(v)
}
function fnName(f) {
  if (f.name) return label(f.name)
  const p = f.parent
  if (ts.isVariableDeclaration(p) || ts.isPropertyAssignment(p)) return label(p.name)
  if (invoke(p)) return label(p.expression) + "#" + p.arguments.indexOf(f)
  if (ts.isJsxExpression(p) && attr(p.parent))
    return label(p.parent.parent.parent.tagName) + "." + label(p.parent.name)
  return "<anonymous>"
}
function owner(n) {
  const a = []
  for (let f = n.parent; f; f = f.parent) if (fun(f) || ts.isClassLike(f)) a.unshift(fnName(f))
  return a.join("/") || "(module)"
}
function exit(b) {
  if (!b) return false
  const n = ts.isBlock(b) ? b.statements.at(-1) : b
  return !!n && (ts.isReturnStatement(n) || ts.isThrowStatement(n))
}
function pos(n) {
  const sf = n.getSourceFile(),
    start = n.getStart(sf),
    end = n.end
  return {
    start,
    end,
    line: sf.getLineAndCharacterOfPosition(start).line + 1,
    last: sf.getLineAndCharacterOfPosition(end - 1).line + 1,
  }
}
function extract({ side, program, file, local, changed, declaration: dec }) {
  const sources = program.getSourceFiles().filter(local)
  const selected = new Set(changed)
  // Include the direct static module neighbours without allowing a change in an
  // imported file to count as a source of changes in this comparison.
  for (const sf of sources)
    for (const s of sf.statements) {
      if (!(ts.isImportDeclaration(s) || ts.isExportDeclaration(s)) || !s.moduleSpecifier) continue
      const target = dec(s.moduleSpecifier)
      if (!local(target)) continue
      if (changed.has(file(sf))) selected.add(file(target))
      if (changed.has(file(target))) selected.add(file(sf))
    }
  const docs = sources
    .filter((f) => selected.has(file(f)))
    .sort((a, b) => file(a).localeCompare(file(b), "en"))
  const units = [],
    refs = new Map(),
    atoms = new Map(),
    defs = new Map(),
    returning = new Map(),
    calls = [],
    jsx = [],
    functions = new Map()
  const localEdges = new Map(),
    writes = new Map(),
    aliases = new Map(),
    state = new Map(),
    issues = []
  function problem(n, msg) {
    issues.push({ file: file(n), line: pos(n).line, why: msg })
  }
  // Only count structure owned here, excluding a nested operation that has an
  // independent site. Symbol names are normalized in a separate pass.
  let skipNested = null
  function shape(n, normalized = false) {
    if (!n) return null
    if (skipNested && n !== skipNested && atoms.has(n)) {
      const parts = atoms
        .get(n)
        .filter(
          (x) =>
            !x.formal && ["argument", "property", "array", "jsx", "assignment", "condition"].includes(x.kind),
        )
      if (parts.length) return ["slot", parts.map((x) => x.kind)]
    }
    if (ts.isParenthesizedExpression(n)) return shape(n.expression, normalized)
    if (fun(n)) return ["lambda", n.parameters.map((p) => shape(p, normalized))]
    if (ts.isJsxElement(n) || ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
      return ["jsx", raw(n.openingElement?.tagName || n.tagName)]
    }
    if (ts.isJsxFragment(n)) return ["fragment"]
    if (ts.isIdentifier(n)) {
      const d = normalized && dec(n)
      if (d && aliases.has(d)) return ["id", aliases.get(d)]
      return ["id", n.text]
    }
    if (ts.isLiteralExpression(n)) return [n.kind, n.text]
    if (ts.isBinaryExpression(n))
      return [n.kind, n.operatorToken.kind, shape(n.left, normalized), shape(n.right, normalized)]
    if (ts.isPrefixUnaryExpression(n) || ts.isPostfixUnaryExpression(n))
      return [n.kind, n.operator, shape(n.operand, normalized)]
    const items = []
    ts.forEachChild(n, (c) => {
      items.push(shape(c, normalized))
    })
    return items.length ? [n.kind, ...items] : [n.kind, n.getText()]
  }
  function createUnit(n, kind, name, val, container = n, detail = {}) {
    const u = {
      id: units.length,
      file: file(n),
      owner: owner(n),
      kind,
      name,
      focus: changed.has(file(n)),
      ...pos(n),
      preview: label(val || n),
      ...detail,
    }
    units.push(u)
    refs.set(u.id, { n, val, container })
    add(atoms, n, u)
    return u
  }
  function link(x, y, label, port = null) {
    if (!x || !y || x.id === y.id) return
    const k = [x.id, y.id, label, port].join("|")
    if (!localEdges.has(k)) localEdges.set(k, [x.id, y.id, label, port])
  }
  function nearest(n) {
    for (let p = n; p; p = p.parent) {
      const candidates = atoms.get(p)
      if (candidates) return candidates.find((x) => !x.shell) || candidates[0]
      if (fun(p) || ts.isStatement(p)) break
    }
  }
  function enclosing(n) {
    for (let p = n.parent; p; p = p.parent) {
      if (fun(p) || ts.isBlock(p)) break
      const par = atoms.get(p)
      if (par) return par.find((x) => !x.shell) || par[0]
      if (ts.isStatement(p)) break
    }
  }
  const gates = new Map()
  function gate(x) {
    if (!gates.has(x)) gates.set(x, createUnit(x, "condition", "test", x))
  }
  function resolveFn(n) {
    let t = expr(n)
    for (let i = 0; i < 8 && t; i++) {
      if (fun(t)) return t
      if (!ts.isIdentifier(t) && !ts.isPropertyAccessExpression(t)) return
      const d = dec(ts.isIdentifier(t) ? t : t.name)
      if (!local(d)) return
      if (fun(d)) return d
      if (isConst(d)) t = expr(d.initializer)
      else if (ts.isExportAssignment(d)) t = expr(d.expression)
      else return
    }
  }
  for (const sf of docs) {
    if (sf.parseDiagnostics.length) {
      problem(sf, "parse")
      continue
    }
    enumerate(sf, (x) => {
      const n = x.node,
        v = expr(x.value)
      const implicit = !x.value && x.kind === "jsx"
      const wrapper = !!(
        fun(v) ||
        (v && (ts.isJsxElement(v) || ts.isJsxSelfClosingElement(v) || ts.isJsxFragment(v)))
      )
      const name =
        x.kind === "argument"
          ? label(x.container.expression).slice(-72) + "#" + x.index
          : x.kind === "return"
            ? "return"
            : x.kind === "arrow"
              ? "arrow"
              : x.dest
      const u = createUnit(n, x.kind, name, x.value, x.container, { shell: wrapper, implicit })
      if (x.kind === "variable") {
        const bind = (z) => {
          if (ts.isIdentifier(z)) defs.set(z.parent, u)
          else if (z.elements) for (const prop of z.elements) if (prop.name) bind(prop.name)
        }
        bind(n.name)
        if (isConst(n) && ts.isIdentifier(n.name) && !wrapper) {
          // Derive rename hints only in unambiguous same-scope assignments.
          u.aliasCandidate = !n.parent.parent.modifiers?.some((m) => m.kind === K.ExportKeyword)
        }
        if (
          ts.isArrayBindingPattern(n.name) &&
          v &&
          invoke(v) &&
          /(?:^|\.)useState$/.test(raw(v.expression))
        ) {
          const [a, b] = n.name.elements
          if (a?.name && b?.name) state.set(b, a)
        }
      }
      if (x.kind === "assignment" && ts.isIdentifier(n.left)) {
        const d = dec(n.left)
        if (d) add(writes, d, u)
      }
      if (x.kind === "return" || x.kind === "arrow") add(returning, ts.findAncestor(n, ts.isFunctionLike), u)
    })
    walk(sf, (n) => {
      if (fun(n)) {
        const args = []
        for (const p of n.parameters) {
          const fields = new Map()
          function formal(d, key) {
            const u = createUnit(d, "parameter", key || label(d.name), d.name, d, { formal: true })
            defs.set(d, u)
            fields.set(key, u)
          }
          if (ts.isIdentifier(p.name)) formal(p, "")
          else if (ts.isObjectBindingPattern(p.name)) {
            for (const b of p.name.elements) if (!b.dotDotDotToken) formal(b, label(b.propertyName || b.name))
          }
          args.push(fields)
        }
        functions.set(n, args)
      }
      if (ts.isIfStatement(n) || ts.isConditionalExpression(n)) gate(n.condition || n.expression)
      if (ts.isWhileStatement(n) || ts.isDoStatement(n) || ts.isSwitchStatement(n)) gate(n.expression)
      if (
        ts.isBinaryExpression(n) &&
        [K.AmpersandAmpersandToken, K.BarBarToken].includes(n.operatorToken.kind)
      ) {
        if (ts.isJsxExpression(n.parent) || ts.isExpressionStatement(n.parent)) gate(n.left)
      }
      if (ts.isJsxExpression(n) && n.expression && !attr(n.parent)) {
        // JSX children each own their data; an entire return shell does not.
        const inside = expr(n.expression)
        createUnit(n, "jsx-value", "children", n.expression, n, {
          shell: !!(
            ts.isConditionalExpression(inside) ||
            ts.isJsxElement(inside) ||
            ts.isJsxSelfClosingElement(inside) ||
            fun(inside)
          ),
        })
      }
      if (ts.isPropertySignature(n) && n.type) {
        const t = ts.findAncestor(n, (x) => ts.isInterfaceDeclaration(x) || ts.isTypeAliasDeclaration(x))
        const u = createUnit(n, "type", (t ? label(t.name) : owner(n)) + "." + label(n.name), n)
        defs.set(n, u)
      }
      if (ts.isExpressionStatement(n) && !atoms.has(n.expression)) {
        const z = n.expression
        createUnit(n, "statement", ts.isCallExpression(z) ? label(z.expression) : "expression", z)
      }
      if (ts.isReturnStatement(n) && !n.expression) createUnit(n, "exit", "return", n)
      if (ts.isThrowStatement(n)) createUnit(n, "throw", "throw", n.expression)
      if (ts.isCallExpression(n) || ts.isNewExpression(n)) calls.push(n)
      if (tag(n)) jsx.push(n)
    })
  }
  // Determine local renaming candidates in two passes, scoped by declaration.
  const candidates = new Map()
  for (const u of units)
    if (u.aliasCandidate) {
      const { val } = refs.get(u.id)
      add(candidates, u.file + "::" + u.owner + "::" + hash(shape(val)), u)
    }
  for (const [key, list] of candidates) if (list.length === 1) aliases.set(refs.get(list[0].id).n, key)
  for (const u of units) {
    const { n, val } = refs.get(u.id)
    const bits = (norm) => [
      u.implicit ? "implicit" : shape(val, norm),
      u.kind === "assignment" ? n.operatorToken.kind : null,
    ]
    u.sig = hash(bits(false))
    u.normal = hash(bits(true))
    skipNested = n
    u.surface = hash(bits(false))
    skipNested = null
    if (u.kind === "variable" && aliases.has(n)) u.rename = aliases.get(n)
  }
  function controlled(u, n) {
    u.guard = []
    u.normalGuard = []
    function depend(cond, dir) {
      const g = gates.get(cond)
      if (!g || g === u) return
      u.guard.push([g.sig, dir])
      u.normalGuard.push([g.normal, dir])
      link(g, u, "条件:" + dir)
    }
    for (let c = n, p = n.parent; p && !fun(p); c = p, p = p.parent) {
      if (ts.isIfStatement(p) && c !== p.expression) depend(p.expression, c === p.thenStatement ? "真" : "偽")
      if (ts.isConditionalExpression(p) && c !== p.condition)
        depend(p.condition, c === p.whenTrue ? "真" : "偽")
      if ((ts.isWhileStatement(p) || ts.isDoStatement(p)) && c === p.statement) depend(p.expression, "ループ")
      if (ts.isBinaryExpression(p) && p.right === c && gates.has(p.left))
        depend(p.left, p.operatorToken.kind === K.AmpersandAmpersandToken ? "真" : "偽")
      if (ts.isSwitchStatement(p) && c !== p.expression) depend(p.expression, "選択")
      if (ts.isBlock(p))
        for (const s of p.statements) {
          if (s === c) break
          if (ts.isIfStatement(s) && exit(s.thenStatement) !== exit(s.elseStatement))
            depend(s.expression, exit(s.thenStatement) ? "早期終了の後" : "elseで終了した後")
        }
    }
  }
  for (const u of units) {
    const { n } = refs.get(u.id)
    controlled(u, n)
    // Pass a nested result to the one expression consuming it. Exclude
    // declarations that only contain a callback body or a JSX subtree.
    if (!["parameter", "type", "exit", "return", "jsx-value"].includes(u.kind) && !fun(n)) {
      const parent = enclosing(n)
      if (parent && !parent.shell && !["type", "parameter"].includes(parent.kind)) {
        let direct = true
        // A local call with a known implementation returns through its actual
        // return sites. Do not assume every argument influences the result.
        if (u.kind === "argument" && functions.has(resolveFn(refs.get(u.id).container.expression)))
          direct = false
        if (direct) link(u, parent, "式の構成")
      }
    }
  }
  // Per-property channels keep neighbouring JSX attributes independent.
  const fields = new Map()
  function port(p, k) {
    if (!fields.has(p)) fields.set(p, new Map())
    const f = fields.get(p)
    if (!f.has(k)) {
      const t = defs.get(p)
      if (!t) return
      const u = { ...t, id: units.length, name: t.name + "." + k, formal: true, virtual: true }
      units.push(u)
      f.set(k, u)
      link(t, u, "引数の項目")
    }
    return f.get(k)
  }
  for (const sf of docs)
    walk(sf, (n) => {
      if (!ts.isIdentifier(n)) return
      const par = n.parent
      if (ts.isPropertyAccessExpression(par) && par.name === n) {
        const d = dec(n)
        if (d && ts.isPropertySignature(d)) link(defs.get(d), nearest(par), "型の利用")
        return
      }
      if (
        (ts.isPropertyAssignment(par) ||
          ts.isJsxAttribute(par) ||
          ts.isBindingElement(par) ||
          ts.isVariableDeclaration(par) ||
          ts.isParameter(par)) &&
        par.name === n
      )
        return
      if (ts.isBinaryExpression(par) && par.left === n && par.operatorToken.kind === K.EqualsToken) return
      if (ts.isPropertySignature(par) || ts.isImportSpecifier(par)) return
      const d = dec(n),
        u = nearest(n)
      if (!d || !u || u.formal || u.kind === "type" || u.shell) return
      let from = defs.get(d)
      if (ts.isParameter(d) && ts.isPropertyAccessExpression(par) && par.expression === n)
        from = port(d, par.name.text)
      if (from && from.kind === "variable" && from.shell && fun(refs.get(from.id)?.val)) return
      link(from, u, "値:" + n.text)
      for (const w of writes.get(d) || []) {
        if (w.file === u.file && w.start < u.start) link(w, u, "代入:" + n.text)
      }
    })
  function atom(n, kind) {
    return atoms.get(n)?.find((v) => v.kind === kind)
  }
  function fnPort(n) {
    return file(n) + "@" + n.getStart()
  }
  const importsResolved = new Set(),
    unresolved = new Set()
  for (const c of calls) {
    const fn = resolveFn(c.expression),
      args = functions.get(fn),
      dest = nearest(c)
    const op = label(c.expression)
    if (args) {
      importsResolved.add(c)
      for (const [i, arg] of (c.arguments || []).entries()) {
        if (ts.isSpreadElement(arg)) {
          problem(arg, "展開した引数")
          break
        }
        const k = atom(arg, "argument")
        if (args[i]?.has("")) link(k, args[i].get(""), "実引数→仮引数", fnPort(c))
        else if (args[i] && ts.isObjectLiteralExpression(arg)) {
          for (const prop of arg.properties)
            if (prop.name)
              link(atom(prop, "property"), args[i].get(label(prop.name)), "項目→分割代入", fnPort(c))
        }
      }
      for (const ret of returning.get(fn) || []) link(ret, dest, "戻り値→呼び出し元", fnPort(c))
    } else if (dest) {
      unresolved.add(c)
      if (dest.focus && op) dest.opaqueCall = true
    }
    const sr = state.get(dec(c.expression))
    if (sr && c.arguments?.length) link(atom(c.arguments[0], "argument"), defs.get(sr), "状態更新")
    if (/(^|\.)(useEffect|useLayoutEffect)$/.test(op) && c.arguments?.length > 1 && fun(c.arguments[0])) {
      // The deps list controls scheduling. Keep this as supporting context;
      // scheduling alone is not proof all nested branches now execute.
      const deps = atom(c.arguments[1], "argument"),
        cb = atom(c.arguments[0], "argument")
      link(deps, cb, "再実行の契機")
    }
  }
  for (const n of jsx) {
    const fn = resolveFn(n.tagName),
      args = functions.get(fn)
    if (!args?.[0]) continue
    const p = fn.parameters[0],
      key = fnPort(n)
    const items = n.attributes.properties
    const seen = new Set()
    for (const x of items.slice().reverse()) {
      if (ts.isJsxSpreadAttribute(x)) {
        problem(x, "JSXの属性展開")
        break
      }
      const name = label(x.name)
      if (seen.has(name)) continue
      seen.add(name)
      const tgt = args[0].get(name) || (args[0].has("") ? port(p, name) : null)
      if (tgt) link(atom(x, "jsx"), tgt, "JSX属性→引数:" + name, key)
      else if (changed.has(file(n))) problem(x, "JSXの受け先未確定")
    }
  }
  // Syntax IDs within a revision are sufficient for data dependencies.
  // Across revisions compare only components with a supported semantic key.

  for (const u of units) {
    if (u.virtual) continue
    const k = u.file + "|" + u.owner + "|" + u.kind + "|" + u.name
    u.scopeKey = k
    if (u.shell) u.wrapperReason = "内側の処理を別に追跡"
  }
  return {
    side,
    files: docs.map(file),
    stats: {
      functions: functions.size,
      calls: calls.length,
      localCalls: importsResolved.size,
      opaqueCalls: unresolved.size,
    },
    units,
    edges: [...localEdges.values()],
    issues,
  }
}
module.exports = { extract }
