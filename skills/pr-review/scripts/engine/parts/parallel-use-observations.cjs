"use strict"

const { ts } = require("../ast-try/lib.cjs")
const { compactRefs } = require("./observation-refs.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const K = ts.SyntaxKind
const unwrap = (n) => n && ts.skipOuterExpressions(n)
const unique = (xs) => [...new Set(xs.filter(Boolean))]

// Compare two edited components. Only join paths with the same producer
// declaration, JSX component, attribute and nested object field.
module.exports = function parallelUses(L, diff, { warnings = [] } = {}) {
  const edits = parseChanges(diff), checker = L.prog.getTypeChecker()
  const groups = new Map(), questions = []
  const ref = (n) => "repo/" + L.rel(n.getSourceFile().fileName) + ":" + L.line(n)
  const hit = (n) => edits.get(L.rel(n.getSourceFile().fileName))?.has(L.line(n))
  function declaration(n) {
    if (!n || !ts.isIdentifier(n)) return
    const symbol = ts.isShorthandPropertyAssignment(n.parent)
      ? checker.getShorthandAssignmentValueSymbol(n.parent)
      : checker.getSymbolAtLocation(n)
    const resolved = symbol?.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(symbol) : symbol
    if (resolved?.declarations?.length === 1) return resolved.declarations[0]
  }

  // External JSX components and hooks need not have declarations in a
  // snapshot. Never match two unresolved relative imports by spelling.
  function target(n) {
    const d = declaration(n)
    if (d) return [L.rel(d.getSourceFile().fileName), d.pos]
    if (!n || !ts.isIdentifier(n)) return
    const imp = checker.getSymbolAtLocation(n)?.declarations?.[0]
    if (!imp || !(ts.isImportClause(imp) || ts.isImportSpecifier(imp))) return
    const specifier = ts.findAncestor(imp, ts.isImportDeclaration)?.moduleSpecifier
    if (!specifier || !ts.isStringLiteral(specifier) || !/^(?:@[\w.-]+\/)?[\w-][\w.-]*$/.test(specifier.text)) return
    return [specifier.text, ts.isImportClause(imp) ? "default" : (imp.propertyName ?? imp.name).text]
  }

  function emit(kind, title, a, b, fact, ask) {
    const sites = unique([...a, ...b].filter(hit).map(ref))
    const refs = unique([...a, ...b].map(ref))
    const describe = (side, nodes) => side + "（" + compactRefs(nodes.map(ref)) + "）"
    questions.push({
      kind, title, ask,
      fact: describe(fact[0], a) + "。" + describe(fact[1], b) + "。",
      sites: sites.map((ref) => ({ ref })),
      peers: refs.filter((r) => !sites.includes(r)),
    })
  }
  function attribute(n) {
    return n.initializer && ts.isJsxExpression(n.initializer) && unwrap(n.initializer.expression)
  }

  function effectHook(n) {
    if (!ts.isIdentifier(n)) return
    const d = checker.getSymbolAtLocation(n)?.declarations?.[0]
    const name = d && ts.isImportSpecifier(d) ? (d.propertyName ?? d.name).text : n.text
    if (/^use(?:[A-Z]\w*)?Effect$/.test(name)) return target(n)
  }

  // Match an effect that directly calls ref.current.method(), optionally
  // guarded by a comparison of its dependency with a ref's current value.
  function updates(owner, sink, dep) {
    const prop = sink.parent.properties.find((p) => ts.isJsxAttribute(p) && p.name.text === "ref")
    const receiver = prop && declaration(attribute(prop))
    if (!dep || !receiver || !ts.isBlock(owner.body)) return []
    const result = []
    for (const stmt of owner.body.statements) {
      if (!ts.isExpressionStatement(stmt) || !ts.isCallExpression(stmt.expression)) continue
      const hook = stmt.expression, [fn, deps] = hook.arguments
      if (!fn || !deps || !ts.isArrayLiteralExpression(deps) || !deps.elements.some((x) => declaration(x) === dep)) continue
      if (!(ts.isArrowFunction(fn) || ts.isFunctionExpression(fn))) continue
      const api = effectHook(hook.expression)
      if (!api) continue
      let body = fn.body, guard, previous
      if (ts.isBlock(body) && body.statements.length === 1 && ts.isIfStatement(body.statements[0])) {
        const branch = body.statements[0]
        guard = unwrap(branch.expression)
        if (branch.elseStatement || !ts.isBinaryExpression(guard) ||
            ![K.ExclamationEqualsEqualsToken, K.ExclamationEqualsToken].includes(guard.operatorToken.kind)) continue
        const other = declaration(guard.left) === dep ? guard.right : declaration(guard.right) === dep && guard.left
        if (!other || !ts.isPropertyAccessExpression(other) || other.name.text !== "current") continue
        previous = declaration(other.expression)
        if (!previous || !ts.isVariableDeclaration(previous)) continue
        body = branch.thenStatement
      }
      for (const s of ts.isBlock(body) ? body.statements : [body]) {
        const call = ts.isExpressionStatement(s) ? s.expression : s
        if (!ts.isCallExpression(call)) {
          if (ts.isExpressionStatement(s) && ts.isBinaryExpression(call) && call.operatorToken.kind === K.EqualsToken) continue
          break
        }
        if (!ts.isPropertyAccessExpression(call.expression)) continue
        const obj = call.expression.expression
        if (!ts.isPropertyAccessExpression(obj) || obj.name.text !== "current" || declaration(obj.expression) !== receiver) continue
        result.push({ id: JSON.stringify([api, call.expression.name.text]), method: call.expression.name.text,
          guarded: !!guard, anchors: unique([previous, hook, guard, call, deps, prop]) })
      }
    }
    return result
  }

  function inspect(attr, owner) {
    const value = attribute(attr)
    if (!value || !ts.isIdentifier(attr.name)) return
    const tag = attr.parent.parent.tagName
    if (!ts.isIdentifier(tag) || /^[a-z]/.test(tag.text)) return
    const dest = target(tag)
    if (!dest) return
    // A later spread can override either the value or the ref.
    const props = attr.parent.properties
    if (props.some((p) => ts.isJsxSpreadAttribute(p)) ||
        props.some((p) => p !== attr && p.name.text === attr.name.text)) return
    let limit = 256, truncated = false
    function visit(expr, fields, dep, step, depth) {
      if (!expr) return
      if (--limit < 0 || depth > 24) {
        truncated = true
        return
      }
      const n = unwrap(expr)
      const next = (child, op = step) => visit(child, fields, dep, op, depth + 1)
      if (ts.isIdentifier(n)) {
        const d = declaration(n)
        if (d && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const &&
            ts.findAncestor(d, ts.isFunctionLike) === owner)
          visit(d.initializer, fields, dep || d, step, depth + 1)
      } else if (ts.isObjectLiteralExpression(n)) {
        if (n.properties.some((p) => ts.isSpreadAssignment(p) || ts.isComputedPropertyName(p.name))) return
        for (const p of n.properties) {
          const child = ts.isShorthandPropertyAssignment(p) ? p.name : ts.isPropertyAssignment(p) && p.initializer
          if (child) visit(child, [...fields, p.name.text], dep, step, depth + 1)
        }
      } else if (ts.isConditionalExpression(n)) {
        next(n.whenTrue)
        next(n.whenFalse)
      } else if (ts.isBinaryExpression(n) && [K.QuestionQuestionToken, K.BarBarToken].includes(n.operatorToken.kind)) {
        next(n.left)
        next(n.right)
      } else if (ts.isPropertyAccessExpression(n)) {
        next(n.expression)
      } else if (ts.isElementAccessExpression(n)) {
        if (!step) next(n.expression, { kind: "index", node: n })
      } else if (ts.isCallExpression(n)) {
        const src = declaration(n.expression)
        if (!src || !(ts.isFunctionDeclaration(src) || ts.isVariableDeclaration(src))) return
        if (!step) {
          for (const arg of n.arguments) next(arg, { kind: "argument", node: n })
          return
        }
        const anchors = unique([n, step.node, attr])
        const group = JSON.stringify([L.rel(src.getSourceFile().fileName), src.pos, dest, attr.name.text, fields])
        if (!groups.has(group)) groups.set(group, new Map())
        const routes = groups.get(group)
        const prior = routes.get(attr)
        if (prior) {
          // A single output may use either strategy, or access several keys.
          // Preserve the refs, but don't claim a mixed path has just one mode.
          prior.anchors.push(...anchors)
          if (prior.mode !== step.kind) prior.mode = "mixed"
          if (prior.dep !== dep) prior.effects = []
          return
        }
        const effects = updates(owner, attr, dep)
        routes.set(attr, { owner, dep, mode: step.kind, anchors, effects, label: tag.text + "." + attr.name.text })
      }
    }
    visit(value, [], undefined, undefined, 0)
    if (truncated) warnings.push(ref(attr) + " の属性の追跡が上限に達しました。入力元を確認してください。")
  }

  for (const sf of L.srcs) {
    if (!edits.get(L.rel(sf.fileName))?.size || sf.isDeclarationFile) continue
    L.walk(sf, (n) => {
      if (!ts.isJsxAttribute(n)) return
      const owner = ts.findAncestor(n, ts.isFunctionLike)
      if (owner?.body) inspect(n, owner)
    })
  }
  for (const routes of groups.values()) {
    const rows = [...routes.values()]
    const collect = (rs) => rs.flatMap((r) => r.anchors)
    const indexed = rows.filter((r) => r.mode === "index" && r.anchors.some(hit))
    const passed = rows.filter((r) => r.mode === "argument" && r.anchors.some(hit))
    if (indexed.length && passed.length && new Set([...indexed, ...passed].map((r) => r.owner)).size > 1) {
      emit("値の経路", indexed[0].label + " への値の渡し方", collect(indexed), collect(passed),
        ["関数の戻り値をキーで引きます", "同じ関数の戻り値を別の関数に渡します"],
        "同じ入力で両方の結果を比べてください。キーが見つからない場合や境界で選ぶ値も一致しますか。")
    }
    const seen = new Map()
    for (const row of rows) {
      for (const effect of row.effects) {
        const anchors = [...row.anchors, ...effect.anchors]
        if (!anchors.some(hit)) continue
        if (!seen.has(effect.id)) seen.set(effect.id, [])
        seen.get(effect.id).push({ row, effect, anchors })
      }
    }
    for (const group of seen.values()) {
      // A consumer with both guarded and unconditional calls cannot
      // represent either side of a two-way comparison on its own.
      const conditional = new Set(group.filter(r => r.effect.guarded).map(r => r.row))
      const unconditional = new Set(group.filter(r => !r.effect.guarded).map(r => r.row))
      const guarded = group.filter(r => !unconditional.has(r.row))
      const direct = group.filter(r => !conditional.has(r.row))
      if (!guarded.length || !direct.length ||
          new Set([...guarded, ...direct].map(r => r.row.owner)).size < 2) continue
      emit("更新条件", guarded[0].effect.method + " の呼び出し条件", collect(guarded), collect(direct),
        ["属性に使う値が参照値と異なるときに呼び出します", "同じ属性の更新で、その比較をせずに呼び出します"],
        "初回の呼び出し回数と、値を変えた後の結果を両方で比べてください。初期化の順序に影響しますか。")
    }
  }
  return questions
}
