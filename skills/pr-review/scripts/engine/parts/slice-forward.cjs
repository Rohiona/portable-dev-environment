"use strict"

// Follow the uses of a value, not every instruction from the function entry.
// A slice describes possible dependencies. It is not a trace of a running app.
const path = require("node:path")
const ts = require("typescript")
const K = ts.SyntaxKind
const UNKNOWN = Symbol("unknown")
const MAX_EDGES = 96,
  MAX_ENDPOINTS = 16,
  MAX_DEPTH = 6
const comparison = new Set([
  K.EqualsEqualsEqualsToken,
  K.ExclamationEqualsEqualsToken,
  K.EqualsEqualsToken,
  K.ExclamationEqualsToken,
])
const line = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.getStart()).line + 1
const strip = (n) => ts.skipOuterExpressions(n)

function literal(n) {
  if (!n) return UNKNOWN
  n = strip(n)
  if (n.kind === K.NullKeyword) return null
  if (n.kind === K.TrueKeyword || n.kind === K.FalseKeyword) return n.kind === K.TrueKeyword
  if (ts.isStringLiteralLike(n)) return n.text
  if (ts.isNumericLiteral(n)) return Number(n.text)
  return UNKNOWN
}

function equal(a, op, b) {
  if (a === UNKNOWN || b === UNKNOWN) return UNKNOWN
  const loose = op === K.EqualsEqualsToken || op === K.ExclamationEqualsToken
  if (loose && a != null && b != null && typeof a !== typeof b) return UNKNOWN
  const same = (loose && a == null && b == null) || a === b
  return op === K.EqualsEqualsToken || op === K.EqualsEqualsEqualsToken ? same : !same
}

function enclosing(n) {
  return ts.findAncestor(n.parent, (p) => ts.isFunctionLike(p) || ts.isSourceFile(p))
}

function exit(s) {
  if (!s) return false
  if (ts.isBlock(s)) return exit(s.statements.at(-1))
  if (ts.isIfStatement(s)) return exit(s.thenStatement) && exit(s.elseStatement)
  return ts.isReturnStatement(s) || ts.isThrowStatement(s)
}

function nameOf(expr) {
  return ts.isIdentifier(expr) ? expr.text : ts.isPropertyAccessExpression(expr) ? expr.name.text : "?"
}

// Public API: for calls in one consumer, assume each literal return value
// in turn. Only visit references, dependent branches and their effects.
function createForwardTracer(program, root, inputs) {
  const checker = program.getTypeChecker()
  const indexes = new WeakMap()
  const ref = (n) => "repo/" + path.relative(root, n.getSourceFile().fileName) + ":" + line(n)
  const symbol = (n) => checker.getSymbolAtLocation(n)
  function isReact(expr) {
    const base = ts.isPropertyAccessExpression(expr) ? expr.expression : expr
    return !!symbol(base)?.declarations?.some(
      (d) => ts.findAncestor(d, ts.isImportDeclaration)?.moduleSpecifier.text === "react",
    )
  }
  function uses(id) {
    const scope = enclosing(id)
    let map = indexes.get(scope)
    if (!map) {
      map = new Map()
      function visit(n) {
        if (ts.isIdentifier(n)) {
          const sym = ts.isShorthandPropertyAssignment(n.parent)
            ? checker.getShorthandAssignmentValueSymbol(n.parent)
            : symbol(n)
          if (sym) {
            if (!map.has(sym)) map.set(sym, [])
            map.get(sym).push(n)
          }
        }
        ts.forEachChild(n, visit)
      }
      visit(scope)
      indexes.set(scope, map)
    }
    return (map.get(symbol(id)) || []).filter((n) => n !== id)
  }

  function one(calls, key) {
    const start = key === "undefined" ? undefined : JSON.parse(key)
    const bindings = new Map(),
      gates = new Map(),
      seen = new Set(),
      branches = []
    const candidates = [],
      gaps = new Set(),
      via = new Set(),
      choices = new Map()
    let remaining = MAX_EDGES,
      linked = false
    const note = (n, reason) => gaps.add(reason + " " + ref(n))
    function take(n, depth) {
      if (depth > MAX_DEPTH || --remaining < 0) {
        note(n, "追跡上限")
        return false
      }
      return true
    }
    function add(n, kind, label, conditional = false) {
      if (candidates.length >= MAX_ENDPOINTS) return note(n, "結果上限")
      candidates.push({ node: n, row: { ref: ref(n), kind, label: label.slice(0, 80), conditional } })
    }
    // Endpoints found through a second use of the same binding can sit
    // behind an earlier return. Resolve those guards after collecting uses.
    function reachable(node) {
      for (let n = node; n.parent && !ts.isFunctionLike(n.parent); n = n.parent) {
        const p = n.parent
        if (choices.has(p) && n !== p.condition && n !== choices.get(p)) return false
        if (
          ts.isIfStatement(p) &&
          gates.has(p) &&
          n !== p.expression &&
          n !== (gates.get(p) ? p.thenStatement : p.elseStatement)
        )
          return false
        if (ts.isBlock(p) || ts.isSourceFile(p)) {
          for (const sibling of p.statements) {
            if (sibling === n) break
            if (
              ts.isIfStatement(sibling) &&
              gates.has(sibling) &&
              exit(gates.get(sibling) ? sibling.thenStatement : sibling.elseStatement)
            )
              return false
          }
        }
      }
      return true
    }
    function bind(id, value, depth, stack) {
      if (!id || !ts.isIdentifier(id) || !symbol(id)) return note(id || calls[0], "束縛が不明")
      const sym = symbol(id)
      bindings.set(sym, value)
      via.add(ref(id))
      for (const use of uses(id)) {
        if (remaining < 0) break
        follow(use, value, depth, stack)
      }
    }

    // Delay scanning branches until all references (including boolean
    // aliases) have supplied their decisions. A return exits one body only.
    function follow(node, value, depth = 0, stack = []) {
      if (!take(node, depth)) return
      if (seen.has(node)) return note(node, "循環・複数の経路")
      seen.add(node)
      let n = node
      while (
        ts.isParenthesizedExpression(n.parent) ||
        ts.isAsExpression(n.parent) ||
        ts.isNonNullExpression(n.parent) ||
        ts.isSatisfiesExpression(n.parent)
      )
        n = n.parent
      const p = n.parent
      if (ts.isVariableDeclaration(p) && p.initializer === n) {
        if (!(p.parent.flags & ts.NodeFlags.Const)) return note(p, "再代入可能")
        return bind(p.name, value, depth, stack)
      }
      if (ts.isPrefixUnaryExpression(p) && p.operator === K.ExclamationToken)
        return follow(p, !value, depth, stack)
      if (ts.isBinaryExpression(p)) {
        const op = p.operatorToken.kind
        if (comparison.has(op)) {
          const result = equal(value, op, literal(p.left === n ? p.right : p.left))
          if (result === UNKNOWN) return note(p, "比較対象が不明")
          return follow(p, result, depth, stack)
        }
        if ([K.QuestionQuestionToken, K.BarBarToken, K.AmpersandAmpersandToken].includes(op)) {
          if (p.right === n) {
            note(p, "左辺に依存")
            return follow(p, value, depth, stack)
          }
          const right =
            op === K.QuestionQuestionToken ? value == null : op === K.BarBarToken ? !value : !!value
          if (!right) return follow(p, value, depth, stack)
          return chosen(p, p.right, depth, stack)
        }
        if (op === K.EqualsToken && p.right === n) return add(p, "書込候補", nameOf(p.left), true)
      }
      if ((ts.isIfStatement(p) && p.expression === n) || (ts.isConditionalExpression(p) && p.condition === n))
        branches.push([ref(p), !!value])
      if (ts.isIfStatement(p) && p.expression === n) {
        gates.set(p, !!value)
        return
      }
      if (ts.isSwitchStatement(p) && p.expression === n) {
        gates.set(p, value)
        return
      }
      if (ts.isConditionalExpression(p)) {
        if (p.condition === n) return chosen(p, value ? p.whenTrue : p.whenFalse, depth, stack)
        note(p.condition, "外側の条件に依存")
        return follow(p, value, depth, stack)
      }
      if (ts.isCallExpression(p) && p.arguments.includes(n)) {
        const i = p.arguments.indexOf(n)
        const name = nameOf(p.expression)
        if (
          name === "useState" &&
          isReact(p.expression) &&
          i === 0 &&
          ts.isVariableDeclaration(p.parent) &&
          ts.isArrayBindingPattern(p.parent.name)
        ) {
          const first = p.parent.name.elements[0]
          add(p, "初期値候補", show(value), true)
          note(p, "初回以外の状態は不明")
          if (first && ts.isBindingElement(first)) bind(first.name, value, depth + 1, stack)
          return
        }
        add(p, "引数", name + "#" + (i + 1))
        const fn = checker.getResolvedSignature(p)?.declaration
        if (!fn?.body || !ts.isFunctionLike(fn) || p.arguments.slice(0, i + 1).some(ts.isSpreadElement))
          return note(p, "呼び出し先・引数が不明")
        const param = fn.parameters[i + (fn.parameters[0]?.name?.text === "this" ? 1 : 0)]
        if (!param || param.dotDotDotToken || param.initializer) return note(p, "仮引数が不明")
        linked = true
        return bind(param.name, value, depth + 1, [...stack, p])
      }
      if (ts.isJsxExpression(p)) {
        const attr = p.parent
        if (!ts.isJsxAttribute(attr)) return add(p, "JSX内", show(value), true)
        const tag = attr.parent.parent
        const prop = attr.name.getText()
        add(attr, "属性", nameOf(tag.tagName) + "." + prop + "=" + show(value), true)
        if (/^[a-z]/.test(nameOf(tag.tagName))) return
        const fn = checker.getResolvedSignature(tag)?.declaration
        const name = fn?.parameters?.[0]?.name
        if (!fn?.body || !name || attr.parent.properties.some(ts.isJsxSpreadAttribute))
          return note(attr, "属性の宛先が不明")
        linked = true
        if (ts.isObjectBindingPattern(name)) {
          const field = name.elements.find((e) => (e.propertyName || e.name).getText() === prop)
          if (field && !field.initializer) return bind(field.name, value, depth + 1, [...stack, tag])
        } else if (ts.isIdentifier(name)) {
          const reads = uses(name).filter(
            (x) => ts.isPropertyAccessExpression(x.parent) && x.parent.name.text === prop,
          )
          if (reads.length) {
            for (const x of reads) follow(x.parent, value, depth + 1, [...stack, tag])
            return
          }
        }
        return note(attr, "属性の読み出しが不明")
      }
      if (ts.isReturnStatement(p) || (ts.isArrowFunction(p) && p.body === n)) {
        const fn = ts.isReturnStatement(p) ? enclosing(p) : p
        if (stack.length) return follow(stack.at(-1), value, depth + 1, stack.slice(0, -1))
        if (!ts.isSourceFile(fn) && !fn.modifiers?.some((m) => m.kind === K.AsyncKeyword)) {
          const owners = inputs.callersOf(fn).filter(ts.isCallExpression)
          if (owners.length) {
            linked = true
            via.add(ref(p))
            for (const site of owners.slice(0, 12)) follow(site, value, depth + 1)
            if (owners.length > 12) note(fn, "呼び出し元上限")
            return
          }
        }
        return add(p, "戻り値", show(value))
      }
      note(n, "未対応の式")
    }

    const show = (value) => (value === undefined ? "undefined" : JSON.stringify(value))
    function chosen(test, selected, depth, stack) {
      if (ts.isConditionalExpression(test)) choices.set(test, selected)
      via.add(ref(selected))
      const v = literal(selected)
      if (v !== UNKNOWN) {
        if (ts.isReturnStatement(test.parent) || ts.isArrowFunction(test.parent))
          return add(selected, "戻り値", show(v))
        return follow(test, v, depth, stack)
      }
      describe(selected, true)
    }
    function describe(node, conditional) {
      if (!node || !take(node, 0)) return
      const n = strip(node)
      const v = literal(n)
      if (v !== UNKNOWN) return add(n, "戻り値", show(v), conditional)
      if (ts.isIdentifier(n) && bindings.has(symbol(n)))
        return add(n, "戻り値", show(bindings.get(symbol(n))), conditional)
      if (ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n) || ts.isJsxFragment(n)) {
        const tag = ts.isJsxElement(n) ? n.openingElement : n
        if (tag.tagName) add(tag, "JSX", nameOf(tag.tagName), conditional)
        if (n.children)
          for (const child of n.children) {
            if (ts.isJsxElement(child) || ts.isJsxSelfClosingElement(child)) describe(child, conditional)
            else if (ts.isJsxExpression(child)) note(child, "JSX の子式")
          }
        return
      }
      if (ts.isConditionalExpression(n)) {
        if (choices.has(n)) return
        describe(n.whenTrue, true)
        describe(n.whenFalse, true)
        note(n.condition, "別の条件に依存")
        return
      }
      if (ts.isCallExpression(n)) add(n, "呼出候補", nameOf(n.expression), conditional)
      else if (ts.isAwaitExpression(n)) describe(n.expression, true)
      else if (ts.isArrowFunction(n) || ts.isFunctionExpression(n)) add(n, "戻り値", "関数", conditional)
      else note(n, "出力が不明")
    }

    // Scan only the controlled parts of the statement list. After a guard
    // exits, its alternative controls the remaining statements in this block.
    function scan(s, active, conditional = false) {
      if (!s || remaining < 0) return false
      if (!active && !ancestors.has(s)) return false
      if (!take(s, 0)) return false
      if (ts.isBlock(s) || ts.isSourceFile(s)) {
        for (const child of s.statements) {
          if (scan(child, active, conditional)) return true
          if (
            gates.has(child) &&
            ts.isIfStatement(child) &&
            exit(child.thenStatement) !== exit(child.elseStatement)
          )
            active = true
          else if (
            active &&
            ts.isIfStatement(child) &&
            !gates.has(child) &&
            (exit(child.thenStatement) || exit(child.elseStatement))
          )
            conditional = true
        }
      } else if (ts.isIfStatement(s)) {
        if (gates.has(s)) {
          via.add(ref(s))
          return scan(gates.get(s) ? s.thenStatement : s.elseStatement, true, conditional)
        }
        const yes = scan(s.thenStatement, active, true)
        const no = scan(s.elseStatement, active, true)
        if (active) note(s, "別の条件に依存")
        return yes && no
      } else if (ts.isSwitchStatement(s) && gates.has(s)) {
        const clauses = s.caseBlock.clauses
        if (clauses.some((c) => ts.isCaseClause(c) && literal(c.expression) === UNKNOWN)) {
          note(s, "case の値が不明")
          return false
        }
        let i = clauses.findIndex((c) => ts.isCaseClause(c) && literal(c.expression) === gates.get(s))
        if (i < 0) i = clauses.findIndex(ts.isDefaultClause)
        if (i >= 0)
          for (const c of clauses.slice(i))
            for (const child of c.statements) {
              if (ts.isBreakStatement(child)) return false
              if (scan(child, true, conditional)) return true
            }
      } else if (ts.isTryStatement(s)) {
        scan(s.tryBlock, active, conditional)
        scan(s.catchClause?.block, active, true)
        scan(s.finallyBlock, active, conditional)
        note(s, "例外経路を含む")
      } else if (ts.isReturnStatement(s) || ts.isThrowStatement(s)) {
        if (ts.isThrowStatement(s)) add(s, "例外", "throw", conditional)
        else if (s.expression) describe(s.expression, conditional)
        else add(s, "戻り値", "undefined", conditional)
        return true
      } else if (ts.isVariableStatement(s)) {
        for (const d of s.declarationList.declarations) {
          if (d.initializer && (ts.isCallExpression(d.initializer) || ts.isAwaitExpression(d.initializer)))
            describe(d.initializer, conditional)
        }
      } else if (ts.isExpressionStatement(s)) {
        const e = s.expression
        if (ts.isBinaryExpression(e) && e.operatorToken.kind === K.EqualsToken)
          add(e, "書込候補", nameOf(e.left), conditional)
        else describe(e, conditional)
      } else note(s, "未対応の制御")
      return false
    }
    for (const call of calls) {
      const fn = enclosing(call)
      if (fn && ts.isFunctionLike(fn) && (ts.isJsxExpression(fn.parent) || ts.isCallExpression(fn.parent))) {
        via.add(ref(fn))
        note(fn, "コールバックの実行条件は別途確認")
      }
      follow(call, start)
    }
    const bodies = new Set(),
      ancestors = new Set()
    for (const gate of gates.keys()) {
      const fn = enclosing(gate)
      const body = ts.isSourceFile(fn) ? fn : fn.body
      for (let n = gate; n && n !== fn; n = n.parent) ancestors.add(n)
      bodies.add(body)
    }
    for (const body of bodies)
      scan(
        body,
        false,
        !!(body?.parent && ts.isFunctionLike(body.parent) && ts.isCallExpression(body.parent.parent)),
      )
    const ends = new Map()
    for (const { node, row } of candidates) {
      if (reachable(node)) ends.set(JSON.stringify(row), row)
    }
    if (!ends.size && !gaps.size) note(calls[0], "結果を特定できず")
    return { value: key, via: [...via], ends: [...ends.values()], gaps: [...gaps], linked, branches }
  }

  return (calls, keys) => keys.map((key) => one(calls, key))
}

module.exports = { createForwardTracer }
