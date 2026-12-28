// Compare how each caller divides the values one function can return.
// Types and syntax only: no project code runs.
//
// The guard comparison (ts-guards.cjs) asks whether a change departs from what
// unchanged code agrees on. This one compares the callers of one function with
// each other, including callers written in the same change, where no earlier
// agreement exists.
"use strict"
const path = require("node:path")
const ts = require("typescript")
const K = ts.SyntaxKind,
  F = ts.TypeFlags
const skip = (f) =>
  /(^|\/)(__tests__|__mocks__|__fixtures__|tests?|test-support|fixtures?|testing|e2e|mocks?|stories)\//i.test(f) ||
  /\.(?:test|spec|fake|stories|d)\.[cm]?tsx?$/i.test(f)
// A long list of codes is handled a few at a time by every caller. Comparing
// those callers says nothing, so leave such functions to the reviewer.
const MAX_VALUES = 8
const ABSENT = ["null", "undefined"]
const FALSY = [...ABSENT, '""', "0", "false"]
const EQUALITY = [
  K.EqualsEqualsEqualsToken,
  K.ExclamationEqualsEqualsToken,
  K.EqualsEqualsToken,
  K.ExclamationEqualsToken,
]
const line = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.getStart()).line + 1
const lastLine = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.end).line + 1
const walk = (n, f) => {
  f(n)
  ts.forEachChild(n, (c) => walk(c, f))
}

// One key per value a caller can tell apart. A wider type has no key.
function unit(t) {
  const f = t.flags
  if (f & F.Null) return "null"
  if (f & (F.Undefined | F.Void)) return "undefined"
  if (f & F.BooleanLiteral) return t.intrinsicName
  if (f & F.StringLiteral) return JSON.stringify(t.value)
  if (f & F.NumberLiteral) return String(t.value)
}

function domain(type) {
  if (!type.isUnion()) return
  const keys = []
  for (const t of type.types) {
    const k = unit(t)
    if (k === undefined) return
    if (!keys.includes(k)) keys.push(k)
  }
  const named = keys.filter((k) => !ABSENT.includes(k) && k !== "true" && k !== "false")
  if (keys.length < 3 || named.length < 2) return
  return keys
}

// The value compared against must be one fixed value, never a variable that
// could hold several.
function fixed(expr, checker) {
  const t = checker.getTypeAtLocation(expr)
  return t.isUnion() ? undefined : unit(t)
}

function split(blocks, keys) {
  return blocks.flatMap((b) => {
    const inside = b.filter((k) => keys.includes(k)),
      rest = b.filter((k) => !keys.includes(k))
    return inside.length && rest.length ? [inside, rest] : [b]
  })
}

function owner(n) {
  for (let p = n.parent; p; p = p.parent) {
    if (ts.isSourceFile(p) || ts.isFunctionLike(p)) return p
  }
}

function top(n) {
  while (n.parent && !ts.isSourceFile(n.parent)) n = n.parent
  return n
}

function label(decl) {
  const name = decl.name || (ts.isVariableDeclaration(decl.parent) || ts.isPropertyAssignment(decl.parent) || ts.isPropertyDeclaration(decl.parent) ? decl.parent.name : undefined)
  return name && ts.isIdentifier(name) ? name.text : undefined
}

function reader(checker) {
  // Record what one place does with the value: a test divides the values,
  // anything else passes the value on, where it may be divided further.
  function use(site, e) {
    while (ts.isParenthesizedExpression(e.parent)) e = e.parent
    const p = e.parent
    const test = (keys) => {
      site.blocks = split(site.blocks, keys)
      site.lines.add(line(p))
      site.tests++
    }
    const pass = () => {
      site.open = true
    }
    if (ts.isBinaryExpression(p)) {
      const op = p.operatorToken.kind
      if (EQUALITY.includes(op)) {
        const key = fixed(p.left === e ? p.right : p.left, checker)
        if (key === undefined) return pass()
        const loose = op === K.EqualsEqualsToken || op === K.ExclamationEqualsToken
        return test(loose && ABSENT.includes(key) ? ABSENT : [key])
      }
      if (p.left !== e) return pass()
      if (op === K.AmpersandAmpersandToken) return test(FALSY)
      if (op === K.BarBarToken) return test(FALSY), pass()
      if (op === K.QuestionQuestionToken) return test(ABSENT), pass()
      return pass()
    }
    if (ts.isPrefixUnaryExpression(p) && p.operator === K.ExclamationToken) return test(FALSY)
    if ((ts.isIfStatement(p) || ts.isWhileStatement(p) || ts.isDoStatement(p)) && p.expression === e)
      return test(FALSY)
    if ((ts.isConditionalExpression(p) || ts.isForStatement(p)) && p.condition === e) return test(FALSY)
    if (ts.isSwitchStatement(p) && p.expression === e) return cases(site, p)
    if (ts.isCallExpression(p) && p.arguments.length === 1 && p.arguments[0] === e) {
      const f = p.expression
      if (ts.isIdentifier(f) && f.text === "Boolean") return test(FALSY)
      if (ts.isPropertyAccessExpression(f) && f.name.text === "includes") {
        let list = f.expression
        while (ts.isParenthesizedExpression(list) || ts.isAsExpression(list)) list = list.expression
        if (ts.isArrayLiteralExpression(list)) {
          const keys = list.elements.map((item) => fixed(item, checker))
          if (keys.length && !keys.includes(undefined)) return test(keys)
        }
      }
      return pass()
    }
    if (ts.isExpressionStatement(p)) return
    pass()
  }

  // Labels that share one body are handled together. Labels that share a body
  // with default stay with the values the switch does not name.
  function cases(site, sw) {
    const groups = []
    let pending = [],
      withDefault = false
    for (const clause of sw.caseBlock.clauses) {
      if (ts.isDefaultClause(clause)) withDefault = true
      else {
        const key = fixed(clause.expression, checker)
        if (key === undefined) return void (site.open = true)
        pending.push(key)
      }
      if (clause.statements.length) {
        if (!withDefault && pending.length) groups.push(pending)
        pending = []
        withDefault = false
      }
    }
    if (!withDefault && pending.length) groups.push(pending)
    for (const keys of groups) site.blocks = split(site.blocks, keys)
    site.lines.add(line(sw))
    site.tests++
  }

  // Follow the value into the name it is bound to, within the same function.
  function follow(site, call) {
    let e = call
    while (ts.isParenthesizedExpression(e.parent)) e = e.parent
    const d = e.parent
    if (!ts.isVariableDeclaration(d) || d.initializer !== e) return use(site, call)
    if (!ts.isIdentifier(d.name)) return void (site.open = true)
    if (!(d.parent.flags & ts.NodeFlags.Const)) site.open = true
    const symbol = checker.getSymbolAtLocation(d.name)
    walk(owner(d), (n) => {
      if (!ts.isIdentifier(n) || n === d.name || n.text !== d.name.text) return
      if (ts.isShorthandPropertyAssignment(n.parent)) {
        if (checker.getShorthandAssignmentValueSymbol(n.parent) === symbol) site.open = true
      } else if (checker.getSymbolAtLocation(n) === symbol) use(site, n)
    })
  }
  return follow
}

function describe(blocks) {
  return blocks.map((b) => b.join("・")).join("／")
}

function analyze(program, root, changes) {
  const metrics = { functions: 0, wide: 0, sites: 0, questions: 0, pairs: 0 }
  const checker = program.getTypeChecker()
  const rel = (sf) => path.relative(root, sf.fileName)
  const sources = program.getSourceFiles().filter((sf) => !sf.isDeclarationFile && !skip(rel(sf)))
  const local = new Set(sources)
  const signature = (call) => {
    try {
      return checker.getResolvedSignature(call)
    } catch {
      return undefined
    }
  }

  // Start from calls inside the top-level statements this change touches.
  const targets = new Map(),
    rejected = new Set()
  for (const sf of sources) {
    const edit = changes.get(rel(sf))
    if (!edit?.size) continue
    for (const statement of sf.statements) {
      const from = line(statement),
        to = lastLine(statement)
      if (![...edit].some((n) => n >= from && n <= to)) continue
      walk(statement, (n) => {
        if (!ts.isCallExpression(n)) return
        const sig = signature(n),
          decl = sig?.declaration
        if (!decl || targets.has(decl) || rejected.has(decl)) return
        rejected.add(decl)
        if (!ts.isFunctionLike(decl) || !local.has(decl.getSourceFile())) return
        const name = label(decl)
        if (!name) return
        const type = checker.getReturnTypeOfSignature(sig)
        const keys = domain(type)
        if (!keys) return
        if (keys.length > MAX_VALUES) return void metrics.wide++
        rejected.delete(decl)
        targets.set(decl, { name, keys, ref: "repo/" + rel(decl.getSourceFile()) + ":" + line(decl) })
      })
    }
  }
  metrics.functions = targets.size
  if (!targets.size) return { questions: [], metrics, compared: [] }

  const follow = reader(checker)
  const questions = [],
    compared = []
  for (const [decl, target] of targets) {
    const sites = new Map()
    for (const sf of sources) {
      if (!sf.text.includes(target.name)) continue
      const file = rel(sf),
        edit = changes.get(file)
      walk(sf, (n) => {
        if (!ts.isCallExpression(n) || signature(n)?.declaration !== decl) return
        // Calls with the same arguments in one top-level statement read the
        // same value: their tests together are one treatment.
        const key = file + "\n" + top(n).pos + "\n" + n.arguments.map((a) => a.getText()).join(",")
        if (!sites.has(key))
          sites.set(key, { file, edit, ref: "repo/" + file + ":" + line(n), blocks: [target.keys], lines: new Set(), tests: 0, open: false })
        const site = sites.get(key)
        for (let i = line(n); i <= lastLine(n); i++) site.lines.add(i)
        follow(site, n)
      })
    }
    // A place that only passes the value on does not divide it here.
    const tested = [...sites.values()].filter((s) => s.tests)
    for (const s of tested) s.changed = !!s.edit && [...s.lines].some((n) => s.edit.has(n))
    metrics.sites += tested.length
    // Kept beside the questions so that "no question" can be traced to what was compared.
    compared.push({
      name: target.name,
      declaration: target.ref,
      values: target.keys,
      sites: tested.map((s) => ({ ref: s.ref, groups: describe(s.blocks), open: s.open, changed: s.changed })),
    })
    const block = (s, k) => s.blocks.findIndex((b) => b.includes(k))
    const pairs = [],
      involved = new Set()
    for (let i = 0; i < target.keys.length; i++)
      for (let j = i + 1; j < target.keys.length; j++) {
        const a = target.keys[i],
          b = target.keys[j]
        const apart = tested.filter((s) => block(s, a) !== block(s, b))
        const together = tested.filter((s) => !s.open && block(s, a) === block(s, b))
        if (!apart.length || !together.length) continue
        if (![...apart, ...together].some((s) => s.changed)) continue
        pairs.push([a, b])
        for (const s of [...apart, ...together]) involved.add(s)
      }
    if (!pairs.length) continue
    metrics.pairs += pairs.length
    const groups = new Map()
    for (const s of involved) {
      const text = describe(s.blocks) + (s.open ? "（残りは別の処理へ渡す）" : "")
      if (!groups.has(text)) groups.set(text, [])
      groups.get(text).push(s)
    }
    const refs = (list) =>
      list
        .slice(0, 4)
        .map((s) => s.ref)
        .join("、") + (list.length > 4 ? " ほか" + (list.length - 4) + "か所" : "")
    const treatments = [...groups]
      .sort((a, b) => b[0].split("／").length - a[0].split("／").length || a[1][0].ref.localeCompare(b[1][0].ref, "en"))
      .map(([text, list]) => refs(list) + " は " + text + " に分ける")
    const fresh = [...involved].filter((s) => s.changed),
      old = [...involved].filter((s) => !s.changed)
    const shown = pairs
      .slice(0, 3)
      .map(([a, b]) => a + " と " + b)
      .join("、")
    questions.push({
      kind: "戻り値の扱い",
      category: "return-use",
      declaration: target.ref,
      values: target.keys,
      pairs,
      sites: fresh.map((s) => ({ ref: s.ref })),
      peers: [...old.map((s) => s.ref), target.ref],
      title: "戻り値　" + target.name + " の値の分け方が利用先で異なる",
      fact:
        "宣言 " +
        target.ref +
        "。返す値は " +
        target.keys.join("・") +
        "。" +
        treatments.join("。") +
        "。扱いが分かれる値の組は " +
        shown +
        (pairs.length > 3 ? " ほか" + (pairs.length - 3) + "組" : "") +
        "。" +
        (old.length ? "今回の変更にかかる利用先は " + refs(fresh) + "。" : "ここに挙げた利用先は、どれも今回の変更にかかる。"),
      ask:
        "同じ扱いにまとめた値が、その利用先に実際に届くか。届くなら、別々に扱う利用先と結果が食い違わないか、" +
        "利用者に何が見えるかを確かめる。目的が違い、まとめてよい利用先は、その理由を確かめる。",
    })
  }
  questions.sort((a, b) => a.declaration.localeCompare(b.declaration, "en"))
  metrics.questions = questions.length
  return { questions, metrics, compared }
}

module.exports = { analyze }
