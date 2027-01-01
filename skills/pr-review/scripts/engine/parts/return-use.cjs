// Compare how each caller divides the values one function can return.
// Types and syntax only: no project code runs.
//
// The guard comparison (ts-guards.cjs) asks whether a change departs from what
// unchanged code agrees on. This one compares the callers of one function with
// each other, including callers written in the same change, where no earlier
// agreement exists.
"use strict"
const path = require("node:path")
const { createSlicer, forwarded, divergentResults } = require("./slicing.cjs")
const ts = require("typescript")
const K = ts.SyntaxKind,
  F = ts.TypeFlags
const skip = (f) =>
  /(^|\/)(__tests__|__mocks__|__fixtures__|tests?|test-support|fixtures?|testing|e2e|mocks?|stories)\//i.test(
    f,
  ) || /\.(?:test|spec|fake|stories|d)\.[cm]?tsx?$/i.test(f)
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

// A value that returns or throws here does not go on to the tests below.
const leaves = (s) =>
  ts.isReturnStatement(s) ||
  ts.isThrowStatement(s) ||
  (ts.isBlock(s) && s.statements.length > 0 && leaves(s.statements[s.statements.length - 1]))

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
  const name =
    decl.name ||
    (ts.isVariableDeclaration(decl.parent) ||
    ts.isPropertyAssignment(decl.parent) ||
    ts.isPropertyDeclaration(decl.parent)
      ? decl.parent.name
      : undefined)
  return name && ts.isIdentifier(name) ? name.text : undefined
}

// `whole` is the statement the value leaves through when this side returns.
function entry(keys, first, last, whole) {
  const e = { keys, from: line(first), to: lastLine(last), pos: first.pos }
  if (whole && leaves(last)) {
    const fn = owner(whole)
    e.gone = [fn.pos, fn.end, whole.end]
  }
  return e
}

// The lines one value enters, in order, leaving out what follows a return.
function entered(site, value) {
  const gone = [],
    lines = []
  for (const b of site.branches.filter((x) => x.keys.includes(value)).sort((x, y) => x.pos - y.pos)) {
    if (gone.some(([from, to, after]) => b.pos >= after && b.pos >= from && b.pos < to)) continue
    lines.push(b.from === b.to ? "" + b.from : b.from + "-" + b.to)
    if (b.gone) gone.push(b.gone)
  }
  return [...new Set(lines)]
}

function reader(checker) {
  // Where the values on each side of one test go next. Only shapes whose two
  // sides are plain to read leave an entry; from any other test the reviewer
  // reads on by hand.
  function branch(site, cond, yes) {
    let no = site.keys.filter((k) => !yes.includes(k))
    yes = site.keys.filter((k) => yes.includes(k))
    let c = cond
    for (;;) {
      const p = c.parent
      if (ts.isParenthesizedExpression(p)) c = p
      else if (ts.isPrefixUnaryExpression(p) && p.operator === K.ExclamationToken) {
        c = p
        ;[yes, no] = [no, yes]
      } else break
    }
    const p = c.parent
    const put = (keys, node, whole) => {
      if (node && keys.length) site.branches.push(entry(keys, node, node, whole))
    }
    if (ts.isIfStatement(p) && p.expression === c) (put(yes, p.thenStatement, p), put(no, p.elseStatement, p))
    else if (ts.isConditionalExpression(p) && p.condition === c) (put(yes, p.whenTrue), put(no, p.whenFalse))
    else if (ts.isBinaryExpression(p) && p.left === c) {
      const op = p.operatorToken.kind
      if (op === K.AmpersandAmpersandToken) put(yes, p.right)
      else if (op === K.BarBarToken || op === K.QuestionQuestionToken) put(no, p.right)
    }
  }

  // Record what one place does with the value: a test divides the values,
  // anything else passes the value on, where it may be divided further.
  function use(site, e) {
    while (ts.isParenthesizedExpression(e.parent)) e = e.parent
    const p = e.parent
    // `cond` is true for `keys` when `holds`, and for every other value when not.
    const test = (keys, cond, holds) => {
      site.blocks = split(site.blocks, keys)
      site.lines.add(line(p))
      site.tests++
      branch(site, cond, holds ? keys : site.keys.filter((k) => !keys.includes(k)))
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
        const equal = op === K.EqualsEqualsEqualsToken || op === K.EqualsEqualsToken
        return test(loose && ABSENT.includes(key) ? ABSENT : [key], p, equal)
      }
      if (p.left !== e) return pass()
      if (op === K.AmpersandAmpersandToken) return test(FALSY, e, false)
      if (op === K.BarBarToken) return (test(FALSY, e, false), pass())
      if (op === K.QuestionQuestionToken) return (test(ABSENT, e, false), pass())
      return pass()
    }
    if (ts.isPrefixUnaryExpression(p) && p.operator === K.ExclamationToken) return test(FALSY, e, false)
    if ((ts.isIfStatement(p) || ts.isWhileStatement(p) || ts.isDoStatement(p)) && p.expression === e)
      return test(FALSY, e, false)
    if ((ts.isConditionalExpression(p) || ts.isForStatement(p)) && p.condition === e)
      return test(FALSY, e, false)
    if (ts.isSwitchStatement(p) && p.expression === e) return cases(site, p)
    if (ts.isCallExpression(p) && p.arguments.length === 1 && p.arguments[0] === e) {
      const f = p.expression
      if (ts.isIdentifier(f) && f.text === "Boolean") return test(FALSY, p, false)
      if (ts.isPropertyAccessExpression(f) && f.name.text === "includes") {
        let list = f.expression
        while (ts.isParenthesizedExpression(list) || ts.isAsExpression(list)) list = list.expression
        if (ts.isArrayLiteralExpression(list)) {
          const keys = list.elements.map((item) => fixed(item, checker))
          if (keys.length && !keys.includes(undefined)) return test(keys, p, true)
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
    const groups = [],
      bodies = [],
      named = []
    let pending = [],
      withDefault = false
    for (const clause of sw.caseBlock.clauses) {
      if (ts.isDefaultClause(clause)) withDefault = true
      else {
        const key = fixed(clause.expression, checker)
        if (key === undefined) return void (site.open = true)
        pending.push(key)
        named.push(key)
      }
      const body = clause.statements
      if (body.length) {
        if (!withDefault && pending.length) groups.push(pending)
        bodies.push({ keys: pending, rest: withDefault, first: body[0], last: body[body.length - 1] })
        pending = []
        withDefault = false
      }
    }
    if (!withDefault && pending.length) groups.push(pending)
    for (const keys of groups) site.blocks = split(site.blocks, keys)
    for (const b of bodies) {
      const keys = site.keys.filter((k) => b.keys.includes(k) || (b.rest && !named.includes(k)))
      if (keys.length) site.branches.push(entry(keys, b.first, b.last, sw))
    }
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

// One line per place: where to read, and where each value goes when that is plain.
function route(t) {
  const groups = new Map()
  for (const e of t.enters) {
    const key = e.lines.join("、")
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(e.value)
  }
  const parts = [...groups].map(([lines, values]) =>
    lines
      ? values.join("・") + " のとき " + lines + " 行へ入る"
      : values.join("・") + " だけが入る分岐は機械では取り出せない。判定の行の先を読む",
  )
  return (
    t.ref +
    "　利用先の範囲 " +
    t.scope.split(":").pop() +
    " 行。判定の行 " +
    t.tests.join("、") +
    "。" +
    parts.join("。") +
    "。"
  )
}

const ASK =
  "値の追跡は静的な候補。入力元、条件付きの経路と未解決の箇所を確認する。扱いが分かれる値について、利用先ごとに、その値が返ったあと最後に何が起きるかを行で追う。" +
  "画面に何が出るか、何が実行されるか、何が保存されるかを、利用先ごとに書く。" +
  "結果が利用先で違い、利用先の目的の違いで説明できなければ、反例ありにして指摘を出す。" +
  "結果が同じか、目的の違いで説明できるときだけ反例なしにし、outcomes に利用先ごとの結果と根拠の行を書く。" +
  "その値が返る入力が今の作りで入ってこないことは、反例なしの理由にならない。" +
  "入ってくるかどうかは occurs に「ある」「ない」「不明」で別に書く。追い切れない利用先があれば未確認にする。"

function analyze(program, root, changes, beforeRoot) {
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

  // Index by declaration, never by a substring in the consuming file.
  // Collapse only wrappers whose entire body is one unconditional return.
  function canonical(decl) {
    const seen = new Set()
    while (decl && seen.size < 6 && !seen.has(decl)) {
      seen.add(decl)
      if (decl.modifiers?.some((m) => m.kind === K.AsyncKeyword) || decl.asteriskToken) break
      const body = decl.body
      if (!body) break
      const result = ts.isBlock(body)
        ? body.statements.length === 1 &&
          ts.isReturnStatement(body.statements[0]) &&
          body.statements[0].expression
        : body
      if (!result || !ts.isCallExpression(result)) break
      const inner = signature(result)?.declaration
      if (
        !inner ||
        seen.has(inner) ||
        !ts.isFunctionLike(inner) ||
        !local.has(inner.getSourceFile()) ||
        !label(inner)
      )
        break
      decl = inner
    }
    return decl
  }
  const targets = new Map(),
    rejected = new Set()
  function add(declaration, type, property, changedDefinition = false) {
    if (!declaration || !ts.isFunctionLike(declaration) || !local.has(declaration.getSourceFile())) return
    const decl = canonical(declaration)
    const name = label(decl)
    if (!name) return
    const keys = domain(type)
    if (!keys) return
    if (keys.length > MAX_VALUES) {
      if (!rejected.has(decl)) metrics.wide++
      rejected.add(decl)
      return
    }
    if (!targets.has(decl)) targets.set(decl, new Map())
    const set = targets.get(decl)
    if (!set.has(property))
      set.set(property, {
        name: name + (property ? "." + property : ""),
        keys,
        property,
        declarations: new Set(),
        ref: "repo/" + rel(decl.getSourceFile()) + ":" + line(decl),
      })
    const target = set.get(property)
    target.declarations.add(decl)
    target.declarations.add(declaration)
    if (changedDefinition) target.changedDefinition = true
  }

  for (const sf of sources) {
    const edit = changes.get(rel(sf))
    if (!edit?.size) continue
    for (const statement of sf.statements) {
      const from = line(statement),
        to = lastLine(statement)
      if (![...edit].some((n) => n >= from && n <= to)) continue
      walk(statement, (n) => {
        if (ts.isFunctionLike(n) && n.body && label(n)) {
          const sig = checker.getSignatureFromDeclaration(n)
          if (sig) add(n, checker.getReturnTypeOfSignature(sig), "", true)
        }
        if (!ts.isCallExpression(n)) return
        const sig = signature(n)
        if (!sig?.declaration) return
        add(sig.declaration, checker.getReturnTypeOfSignature(sig), "")
        const prop = n.parent
        if (ts.isPropertyAccessExpression(prop) && !ts.isOptionalChain(prop))
          add(sig.declaration, checker.getTypeAtLocation(prop), prop.name.text)
      })
    }
  }
  const counted = new Set()
  if (!targets.size) return { questions: [], metrics, compared: [] }

  const slicer = createSlicer(program, root, beforeRoot)
  const follow = reader(checker)
  const questions = [],
    compared = []
  for (const projections of targets.values())
    for (const target of projections.values()) {
      const sites = new Map(),
        calls = new Set()
      for (const decl of target.declarations) {
        for (const n of slicer.callsFor(decl)) {
          // A wrapper's own call is a relay, not another independent consumer.
          const fn = owner(n)
          if (target.declarations.has(fn) && fn !== decl && canonical(fn) === decl) continue
          calls.add(n)
        }
        if (
          ts.isMethodDeclaration(decl) ||
          ts.isPropertyAssignment(decl.parent) ||
          ts.isPropertyDeclaration(decl.parent)
        ) {
          for (const sf of sources)
            walk(sf, (n) => {
              if (ts.isCallExpression(n) && signature(n)?.declaration === decl) calls.add(n)
            })
        }
      }
      for (const n of calls) {
        let start = n
        if (target.property) {
          const prop = n.parent
          if (
            !ts.isPropertyAccessExpression(prop) ||
            ts.isOptionalChain(prop) ||
            prop.name.text !== target.property
          )
            continue
          start = prop
        }
        const file = rel(n.getSourceFile()),
          edit = changes.get(file)
        const whole = top(n)
        const key = JSON.stringify([file, whole.pos, n.arguments.map((a) => a.getText())])
        if (!sites.has(key))
          sites.set(key, {
            file,
            edit,
            ref: "repo/" + file + ":" + line(n),
            keys: target.keys,
            scope: [line(whole), lastLine(whole)],
            blocks: [target.keys],
            branches: [],
            lines: new Set(),
            tests: 0,
            open: false,
            calls: [],
            seeds: [],
          })
        const site = sites.get(key)
        site.calls.push(n)
        site.seeds.push(start)
        for (let i = line(n); i <= lastLine(start); i++) site.lines.add(i)
        follow(site, start)
      }
      if (!sites.size) continue
      counted.add(projections)
      const ordered = [...sites.values()]
      for (const s of ordered) s.changed = !!s.edit && [...s.lines].some((n) => s.edit.has(n))
      // Prioritize the actual edits when a function has many consumers.
      ordered.sort((a, b) => Number(b.changed) - Number(a.changed) || a.ref.localeCompare(b.ref, "en"))
      if (target.changedDefinition || ordered.some((t) => t.changed)) {
        for (const s of ordered) {
          s.slice = slicer.collect(target, s)
          if (!s.tests) forwarded(s)
        }
      }
      const tested = ordered.filter((s) => s.tests)
      metrics.sites += tested.length
      // Kept beside the questions so that "no question" can be traced to what was compared.
      compared.push({
        name: target.name,
        declaration: target.ref,
        values: target.keys,
        sites: tested.map((s) => ({
          ref: s.ref,
          groups: describe(s.blocks),
          open: s.open,
          changed: s.changed,
        })),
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
      const delta = divergentResults(tested, target.keys)
      for (const s of delta.affected) involved.add(s)
      if (!involved.size) continue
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
        .sort(
          (a, b) =>
            b[0].split("／").length - a[0].split("／").length || a[1][0].ref.localeCompare(b[1][0].ref, "en"),
        )
        .map(([text, list]) => refs(list) + " は " + text + " に分ける")
      const fresh = [...involved].filter((s) => s.changed),
        old = [...involved].filter((s) => !s.changed)
      const shown = pairs
        .slice(0, 3)
        .map(([a, b]) => a + " と " + b)
        .join("、")
      // For each place, where each value of a differing pair goes after the test.
      const paired = target.keys.filter(
        (k) => delta.differences.has(k) || pairs.some((pair) => pair.includes(k)),
      )
      const trace = [...involved]
        .sort((a, b) => a.ref.localeCompare(b.ref, "en"))
        .map((s) => ({
          ref: s.ref,
          sliceId: s.slice?.id,
          scope: "repo/" + s.file + ":" + s.scope[0] + "-" + s.scope[1],
          tests: [...s.lines].sort((a, b) => a - b),
          enters: paired.map((value) => ({ value, lines: entered(s, value) })),
        }))
      questions.push({
        kind: "戻り値の扱い",
        category: "return-use",
        declaration: target.ref,
        values: target.keys,
        pairs,
        differences: [...delta.differences],
        sites: fresh.map((s) => ({ ref: s.ref })),
        peers: [...old.map((s) => s.ref), target.ref],
        trace,
        trail: trace.map(route),
        title:
          "戻り値　" +
          target.name +
          (pairs.length ? " の値の分け方が利用先で異なる" : " の分岐後の結果が異なる"),
        fact:
          "宣言 " +
          target.ref +
          "。返す値は " +
          target.keys.join("・") +
          "。" +
          treatments.join("。") +
          (pairs.length
            ? "。扱いが分かれる値の組は " +
              shown +
              (pairs.length > 3 ? " ほか" + (pairs.length - 3) + "組" : "")
            : "") +
          (delta.differences.size
            ? "。静的に追った戻り先の結果が異なる値は " + [...delta.differences].join("・")
            : "") +
          "。" +
          (old.length
            ? "今回の変更にかかる利用先は " + refs(fresh) + "。"
            : "ここに挙げた利用先は、どれも今回の変更にかかる。"),
        ask: ASK,
      })
    }
  questions.sort((a, b) => a.declaration.localeCompare(b.declaration, "en"))
  metrics.questions = questions.length
  metrics.functions = counted.size
  return { questions, metrics, compared, slices: slicer.slices, warnings: [...slicer.warnings] }
}

module.exports = { analyze }
