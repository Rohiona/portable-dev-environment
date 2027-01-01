// Partition checks by actual declarations. No source or generated JS is executed.
"use strict"
const path = require("node:path")
const fs = require("node:fs")
const ts = require("typescript")
const createProgram = require("../ast-try/projects.cjs")
const K = ts.SyntaxKind,
  F = ts.TypeFlags
const skip = (f) =>
  /(^|\/)(__tests__|tests?|test-support|fixtures?|testing|e2e|mocks?|stories)\//.test(f) ||
  /\.(?:test|spec|fake|stories|d)\.[cm]?tsx?$/.test(f)
const NULL = 1,
  UNDEFINED = 2,
  EMPTY = 4,
  ZERO = 8,
  FALSE = 16
const ABSENT = NULL | UNDEFINED,
  FALSY = ABSENT | EMPTY | ZERO | FALSE
const values = (mask) => ["null", "undefined", '""', "0", "false"].filter((_, i) => mask & (1 << i))
const unwrap = (n) => {
  while (n && ts.isParenthesizedExpression(n)) n = n.expression
  return n
}
const line = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.getStart()).line + 1

// A mask is the set of distinguished boundary values. Only use concrete,
// in-scope types: a missing module or an 'any' must not create a new fact.
function domain(type) {
  let mask = 0
  for (const t of type.isUnion() ? type.types : [type]) {
    const f = t.flags
    if (f & (F.Any | F.Unknown | F.TypeParameter | F.Conditional | F.Never | F.Intersection)) return null
    if (f & F.Null) mask |= NULL
    if (f & (F.Undefined | F.Void)) mask |= UNDEFINED
    if (f & F.String || (f & F.StringLiteral && t.value === "")) mask |= EMPTY
    if (f & F.Number || (f & F.NumberLiteral && t.value === 0)) mask |= ZERO
    if (f & F.Boolean || (f & F.BooleanLiteral && t.intrinsicName === "false")) mask |= FALSE
  }
  return mask
}

function origin(checker) {
  const memo = new Map()
  function unique(sym) {
    if (sym?.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym)
    return sym?.declarations?.length === 1 ? sym.declarations[0] : undefined
  }
  function trace(expr, depth = 0) {
    const n = unwrap(expr)
    if (!n || depth > 8 || ts.isOptionalChain(n)) return
    if (memo.has(n)) return memo.get(n)
    memo.set(n, undefined)
    let decl
    if (ts.isIdentifier(n)) decl = unique(checker.getSymbolAtLocation(n))
    else if (ts.isPropertyAccessExpression(n)) decl = unique(checker.getSymbolAtLocation(n.name))
    else if (ts.isElementAccessExpression(n) && ts.isStringLiteral(n.argumentExpression)) {
      decl = unique(checker.getTypeAtLocation(n.expression).getProperty(n.argumentExpression.text))
    }
    if (!decl) return
    if (ts.isBindingElement(decl)) {
      const pattern = decl.parent,
        field = decl.propertyName || decl.name
      if (
        decl.initializer ||
        decl.dotDotDotToken ||
        !ts.isObjectBindingPattern(pattern) ||
        !ts.isIdentifier(field)
      )
        return
      decl = unique(checker.getTypeAtLocation(pattern).getProperty(field.text))
      if (!decl) return
    }
    if (ts.isVariableDeclaration(decl) && decl.parent.flags & ts.NodeFlags.Const && decl.initializer) {
      decl = trace(decl.initializer, depth + 1) || decl
    }
    if (
      !ts.isPropertySignature(decl) &&
      !ts.isPropertyDeclaration(decl) &&
      !ts.isPropertyAssignment(decl) &&
      !ts.isVariableDeclaration(decl) &&
      !ts.isParameter(decl)
    )
      return
    if (!decl.name || !ts.isIdentifier(decl.name)) return
    memo.set(n, decl)
    return decl
  }
  return trace
}

function sentinel(expr, checker) {
  const n = unwrap(expr)
  if (n.kind === K.NullKeyword) return NULL
  if (ts.isIdentifier(n) && n.text === "undefined" && !checker.getSymbolAtLocation(n)?.declarations?.length)
    return UNDEFINED
  if (ts.isStringLiteralLike(n) && n.text === "") return EMPTY
  if (ts.isNumericLiteral(n) && n.text === "0") return ZERO
  if (n.kind === K.FalseKeyword) return FALSE
  return 0
}

// Normalise positive/negative spelling. truth bits represent the five
// concrete cases; ordinary means "any other present value".
function predicate(node, checker, trace, depth = 0) {
  if (depth > 10) return
  const n = unwrap(node)
  if (ts.isPrefixUnaryExpression(n) && n.operator === K.ExclamationToken) {
    const p = predicate(n.operand, checker, trace, depth + 1)
    if (p) return { ...p, truth: FALSY ^ p.truth, ordinary: !p.ordinary }
    return
  }
  if (ts.isBinaryExpression(n)) {
    const op = n.operatorToken.kind
    if (op === K.BarBarToken || op === K.AmpersandAmpersandToken) {
      const a = predicate(n.left, checker, trace, depth + 1),
        b = predicate(n.right, checker, trace, depth + 1)
      if (!a || !b || a.source !== b.source || a.arg.getText() !== b.arg.getText()) return
      const or = op === K.BarBarToken
      return {
        ...a,
        truth: or ? a.truth | b.truth : a.truth & b.truth,
        ordinary: or ? a.ordinary || b.ordinary : a.ordinary && b.ordinary,
      }
    }
    if (
      ![
        K.EqualsEqualsToken,
        K.EqualsEqualsEqualsToken,
        K.ExclamationEqualsToken,
        K.ExclamationEqualsEqualsToken,
      ].includes(op)
    )
      return
    let arg = n.left,
      value = sentinel(n.right, checker)
    if (!value) {
      arg = n.right
      value = sentinel(n.left, checker)
    }
    if (!value) return
    if (op === K.EqualsEqualsToken || op === K.ExclamationEqualsToken) {
      if (!(value & ABSENT)) return // No assumptions about coercions of 0, false and "".
      value = ABSENT
    }
    const source = trace(arg)
    if (!source) return
    const neg = op === K.ExclamationEqualsToken || op === K.ExclamationEqualsEqualsToken
    return { arg, source, truth: neg ? FALSY ^ value : value, ordinary: neg }
  }
  const source = trace(n)
  if (source) return { arg: n, source, truth: 0, ordinary: true }
}

function parseChanges(text) {
  const files = new Map()
  let current
  for (const s of text.split("\n")) {
    if (s.startsWith("===== ")) {
      const file = s.slice(6)
      current = null
      if (!skip(file) && /\.[cm]?tsx?$/.test(file)) files.set(file, (current = new Set()))
    } else if (current) {
      const m = /^ *(\d+) \+ /.exec(s)
      if (m) current.add(+m[1])
    }
  }
  return files
}

function exits(statement) {
  if (ts.isBlock(statement) && statement.statements.length === 1) statement = statement.statements[0]
  return ts.isReturnStatement(statement) || ts.isThrowStatement(statement)
}

// A type such as 'number' remains 'number' after if (x === 0) return.
// Account for consecutive terminating guards on the SAME receiver; never
// infer that checking a different object with the same interface handles x.
function excludes(node, scope, p, checker, trace) {
  let stmt = node
  while (stmt && stmt !== scope && !ts.isStatement(stmt)) stmt = stmt.parent
  if (!stmt || stmt === scope || !ts.isBlock(stmt.parent)) return 0
  if (!ts.isReturnStatement(stmt) && !ts.isVariableStatement(stmt) && !ts.isIfStatement(stmt)) return 0
  const block = stmt.parent.statements
  const key = unwrap(p.arg).getText()
  let mask = 0
  for (let i = block.indexOf(stmt) - 1; i >= 0; i--) {
    const guard = block[i]
    if (!ts.isIfStatement(guard) || guard.elseStatement || !exits(guard.thenStatement)) break
    const test = unwrap(guard.expression)
    const earlier = predicate(test, checker, trace)
    if (!earlier) {
      // Only step across a pure built-in test; user calls could reassign x.
      if (
        ts.isCallExpression(test) &&
        test.expression.getText() === "Number.isNaN" &&
        test.arguments.length === 1 &&
        test.arguments[0].getText() === key
      )
        continue
      break
    }
    if (earlier.source !== p.source || unwrap(earlier.arg).getText() !== key) break
    mask |= earlier.truth
  }
  return mask
}

// x || y and x ?? y differ only if the replaced value differs from y.
// Ternaries with the same receiver as their normal result are fallbacks too.
function fallback(n, p, checker) {
  const same = (v) => unwrap(v).getText() === unwrap(p.arg).getText()
  if (ts.isConditionalExpression(n)) {
    if (!same(p.ordinary ? n.whenTrue : n.whenFalse)) return
    return sentinel(p.ordinary ? n.whenFalse : n.whenTrue, checker)
  }
  return sentinel(n.right, checker)
}

function collect(program, root, changes, metrics) {
  const checker = program.getTypeChecker()
  const trace = origin(checker)
  const all = new Map()
  const rel = (n) => path.relative(root, n.getSourceFile().fileName)
  for (const sf of program.getSourceFiles()) {
    const file = rel(sf)
    if (sf.isDeclarationFile || skip(file)) continue
    const edits = changes.get(file)
    const seen = new Set()
    function add(node, family, p, scope, unchanged = 0) {
      if (!scope || !p || seen.has(node)) return
      seen.add(node)
      const start = line(node),
        end = sf.getLineAndCharacterOfPosition(node.end).line + 1
      let changed
      if (edits)
        for (let i = start; i <= end; i++)
          if (edits.has(i)) {
            changed = i
            break
          }
      if (changed) metrics.candidates++
      const source = p.source,
        srcFile = rel(source)
      if (skip(srcFile)) return
      const possible = domain(checker.getTypeAtLocation(unwrap(p.arg)))
      if (!possible) return
      // A prior narrowing, default binding, or alias can make the same guard
      // mean something different in this branch. Do not compare across domains.
      const declared = domain(checker.getTypeAtLocation(source.name))
      if (declared == null || declared !== possible) return
      if (changed) metrics.typed++
      const key = JSON.stringify([srcFile, source.getStart(), family, possible])
      if (!all.has(key)) all.set(key, { source, srcFile, family, sites: [] })
      const boundary = (p.ordinary ? FALSY ^ p.truth : p.truth) & possible & ~unchanged
      const excluded = excludes(node, scope, p, checker, trace)
      const ref = "repo/" + file + ":" + (changed || start)
      all
        .get(key)
        .sites.push({
          scope,
          node,
          arg: p.arg,
          possible,
          changed: !!changed,
          boundary,
          excluded,
          ref,
          id: ref + "@" + node.getStart(),
        })
    }
    function visit(n, scope) {
      if (ts.isFunctionLike(n)) scope = n
      if (ts.isIfStatement(n) || ts.isConditionalExpression(n) || ts.isWhileStatement(n)) {
        const test = ts.isConditionalExpression(n) ? n.condition : n.expression
        const p = predicate(test, checker, trace)
        const same = p && ts.isConditionalExpression(n) ? fallback(n, p, checker) : undefined
        add(test, same === undefined ? "branch" : "fallback", p, scope, same)
      } else if (ts.isBinaryExpression(n)) {
        const op = n.operatorToken.kind
        let container = n.parent
        while (ts.isParenthesizedExpression(container)) container = container.parent
        const logical =
          ts.isBinaryExpression(container) &&
          [K.BarBarToken, K.AmpersandAmpersandToken].includes(container.operatorToken.kind)
        const condition =
          ((ts.isIfStatement(container) || ts.isWhileStatement(container)) &&
            unwrap(container.expression) === n) ||
          (ts.isConditionalExpression(container) && unwrap(container.condition) === n)
        if (!logical && !condition && (op === K.QuestionQuestionToken || op === K.BarBarToken)) {
          const source = trace(n.left)
          if (source)
            add(
              n,
              "fallback",
              {
                arg: n.left,
                source,
                ordinary: false,
                truth: op === K.QuestionQuestionToken ? ABSENT : FALSY,
              },
              scope,
              sentinel(n.right, checker),
            )
          else if (op === K.BarBarToken) add(n, "branch", predicate(n, checker, trace), scope)
        } else if (!logical && !condition && op === K.AmpersandAmpersandToken) {
          const whole = predicate(n, checker, trace)
          if (whole) add(n, "branch", whole, scope)
          else if (
            ts.isJsxElement(n.right) ||
            ts.isJsxSelfClosingElement(n.right) ||
            ts.isCallExpression(n.right)
          )
            add(n.left, "branch", predicate(n.left, checker, trace), scope)
        } else if (
          !logical &&
          !condition &&
          (ts.isReturnStatement(container) ||
            ts.isJsxExpression(container) ||
            ts.isArrowFunction(container) ||
            ts.isVariableDeclaration(container) ||
            ts.isPropertyAssignment(container))
        ) {
          add(n, "branch", predicate(n, checker, trace), scope)
        }
      } else if (
        ts.isPrefixUnaryExpression(n) &&
        n.operator === K.ExclamationToken &&
        (ts.isReturnStatement(n.parent) || ts.isJsxExpression(n.parent) || ts.isArrowFunction(n.parent))
      ) {
        add(n, "branch", predicate(n, checker, trace), scope)
      }
      ts.forEachChild(n, (c) => visit(c, scope))
    }
    visit(sf, null)
  }
  return all
}

function summarize(groups, metrics) {
  const questions = []
  for (const { source, srcFile, family, sites } of groups.values()) {
    const fresh = sites.filter((s) => s.changed)
    if (!fresh.length) continue
    const touched = new Set(fresh.map((s) => s.scope))
    const old = sites.filter((s) => !touched.has(s.scope) && !s.excluded)
    if (!old.length) continue
    metrics.comparable += fresh.length
    const distinct = new Map(old.map((s) => [s.scope, s]))
    if (distinct.size < 2 || new Set(old.map((s) => s.boundary)).size !== 1) continue
    metrics.consensus += fresh.length
    const expected = old[0].boundary
    const variations = new Map()
    for (const s of fresh) {
      const difference = (s.boundary ^ expected) & ~s.excluded
      if (!difference) continue
      const actual = expected ^ difference
      if (!variations.has(actual)) variations.set(actual, [])
      variations.get(actual).push({ ref: s.ref, id: s.id })
    }
    for (const [actual, changes] of variations) {
      const name = source.name.text
      const decl = "repo/" + srcFile + ":" + line(source)
      const peers = [...distinct.values()].map((s) => s.ref)
      const differing = values(expected ^ actual)
      const action = family === "fallback" ? "代替値を使う条件" : "分岐で別扱いにする値"
      const render = (mask) => values(mask).join("・") || "該当なし"
      const oldRefs =
        peers.slice(0, 3).join("、") + (peers.length > 3 ? " ほか" + (peers.length - 3) + "か所" : "")
      const newRefs = changes.map((s) => s.ref).join("、")
      questions.push({
        kind: "TypeScript 判定差",
        category: "ts-guard",
        family,
        declaration: decl,
        peers,
        sites: changes,
        differing,
        title: "TypeScript　" + name + " の" + action + "が異なる",
        fact:
          "宣言 " +
          decl +
          "。既存" +
          peers.length +
          "関数は " +
          render(expected) +
          "（" +
          oldRefs +
          "）。今回 " +
          render(actual) +
          "（" +
          newRefs +
          "）。",
        ask:
          differing.join("・") +
          " がこの入力に実際に届くか。目的や前段の検査が違う場合も考え、届くなら結果と利用者への影響を確かめる。",
      })
    }
  }
  questions.sort((a, b) => a.sites[0].ref.localeCompare(b.sites[0].ref, "en"))
  metrics.questions = questions.length
  metrics.sites = questions.reduce((n, q) => n + q.sites.length, 0)
  return questions
}

function analyze(root, text, beforeRoot) {
  const metrics = { candidates: 0, typed: 0, comparable: 0, consensus: 0, questions: 0, sites: 0 }
  const changes = parseChanges(text)
  const fileRoot = path.resolve(root)
  if (![...changes.values()].some((s) => s.size)) return { questions: [], metrics }
  const program = createProgram(fileRoot, ["."], true)
  const groups = collect(program, fileRoot, changes, metrics)
  const result = { questions: summarize(groups, metrics), metrics }
  // The comparison between callers of one function needs the same strict
  // program. It is a separate question: its failure must not drop the guards.
  try {
    result.returns = require("./return-use.cjs").analyze(program, fileRoot, changes, beforeRoot)
  } catch {
    result.returns = { questions: [], warnings: ["戻り値の扱いの比較に失敗。関数の利用先は差分で確認してください。"] }
  }
  return result
}
module.exports = { analyze, collect, parseChanges, skip }
if (require.main === module) {
  const [root, diff, beforeRoot] = process.argv.slice(2)
  process.stdout.write(JSON.stringify(analyze(root, fs.readFileSync(diff, "utf8"), beforeRoot)))
}
