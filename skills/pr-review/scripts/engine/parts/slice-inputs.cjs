"use strict"

// A reading list for the arguments of one call. The edges below describe
// syntax, not which branch runs or which values can occur at runtime.
const path = require("node:path")
const ts = require("typescript")
const K = ts.SyntaxKind
const MAX_ORIGINS = 24,
  MAX_STEPS = 96,
  MAX_CALLERS = 12
const skip = (f) =>
  /(^|\/)(\.\.|node_modules|__tests__|__mocks__|__fixtures__|tests?|test-support|fixtures?|testing|e2e|mocks?|stories)\//i.test(
    f,
  ) || /\.(?:test|spec|fake|stories|d)\.[cm]?[jt]sx?$/i.test(f)
const keyOf = (n) =>
  ts.isIdentifier(n) || ts.isStringLiteralLike(n) || ts.isNumericLiteral(n) ? n.text : undefined
const fixed = (d) => ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const
const alternative = [K.QuestionQuestionToken, K.BarBarToken, K.AmpersandAmpersandToken]

function createInputTracer(program, root) {
  const checker = program.getTypeChecker(),
    files = new Map()
  for (const sf of program.getSourceFiles()) {
    const file = path.relative(root, sf.fileName).split(path.sep).join("/")
    if (!sf.isDeclarationFile && !path.isAbsolute(file) && !skip(file)) files.set(sf, file)
  }

  function binding(n) {
    let s = ts.isShorthandPropertyAssignment(n.parent)
      ? checker.getShorthandAssignmentValueSymbol(n.parent)
      : checker.getSymbolAtLocation(n)
    if (s?.flags & ts.SymbolFlags.Alias) s = checker.getAliasedSymbol(s)
    const d = s?.declarations?.length === 1 && s.declarations[0]
    return d && files.has(d.getSourceFile()) ? d : undefined
  }

  // Match actual declarations, including renamed imports. A type-compatible
  // callback, or a property with the same spelling, is not a direct caller.
  function namespace(n) {
    return (
      ts.isPropertyAccessExpression(n) &&
      ts.isIdentifier(n.expression) &&
      checker.getSymbolAtLocation(n.expression)?.declarations?.some(ts.isNamespaceImport)
    )
  }

  // Build the shared index on demand. Avoid resolving the signature (and
  // hence checking the body) of every call in the program.
  let callers
  function index() {
    const byFunction = new Map(),
      aliases = new Map()
    function target(expr) {
      const chain = []
      let fn
      while (expr) {
        const n = ts.skipOuterExpressions(expr)
        if (ts.isArrowFunction(n) || ts.isFunctionExpression(n)) {
          fn = n
          break
        }
        if (!ts.isIdentifier(n) && !namespace(n)) break
        const d = binding(n)
        if (!d) break
        if (ts.isFunctionDeclaration(d) && d.body) {
          fn = d
          break
        }
        if (aliases.has(d)) {
          fn = aliases.get(d)
          break
        }
        aliases.set(d, undefined) // Break const alias cycles.
        chain.push(d)
        expr = fixed(d) ? d.initializer : ts.isExportAssignment(d) ? d.expression : undefined
      }
      for (const d of chain) aliases.set(d, fn)
      return fn
    }

    function visit(n) {
      let expr
      if (ts.isCallExpression(n)) expr = n.expression
      if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
        if (!ts.isIdentifier(n.tagName) || !/^[a-z]/.test(n.tagName.text)) expr = n.tagName
      }
      const fn = expr && target(expr)
      if (fn) {
        if (!byFunction.has(fn)) byFunction.set(fn, [])
        byFunction.get(fn).push(n)
      }
      ts.forEachChild(n, visit)
    }
    for (const sf of files.keys()) visit(sf)
    return byFunction
  }

  function callersOf(fn) {
    callers ??= index()
    return callers.get(fn) || []
  }

  function inputs(call) {
    const origins = new Map(),
      gaps = new Set(),
      active = new Set(),
      visited = new Map()
    let steps = 0
    function room() {
      if (steps++ < MAX_STEPS && origins.size < MAX_ORIGINS) return true
      gaps.add("入力元の追跡が上限に達した")
      return false
    }
    function mark(n, kind) {
      const sf = n.getSourceFile()
      const ref = "repo/" + files.get(sf) + ":" + (sf.getLineAndCharacterOfPosition(n.getStart()).line + 1)
      if (!origins.has(ref)) origins.set(ref, { ref, kind })
    }

    function parameter(d, keys) {
      const fn = d.parent
      if (d.dotDotDotToken) return gaps.add("残余引数の対応が不明")
      const params = fn.parameters
      const pos = params.indexOf(d) - (params[0].name.text === "this" ? 1 : 0)
      const sites = callersOf(fn)
      if (!sites.length || pos < 0) return gaps.add("仮引数に渡す呼び出し元が不明")
      if (sites.length > MAX_CALLERS) gaps.add("呼び出し元の件数が上限を超えた")
      for (const site of sites.slice(0, MAX_CALLERS)) {
        if (!room()) break
        if (ts.isCallExpression(site)) {
          if (site.arguments.slice(0, pos + 1).some(ts.isSpreadElement)) gaps.add("展開した引数の対応が不明")
          else if (site.arguments[pos]) follow(site.arguments[pos], keys, "呼び出し元の引数")
          else mark(site, "引数の省略")
        } else if (pos === 0) {
          mark(site, "JSX の呼び出し元")
          follow(site.attributes, keys)
        } else gaps.add("JSX の第2引数以降は不明")
      }
    }

    // Carry the selected path through aliases and destructuring until the
    // object or JSX attributes supplying that path are available. A later
    // spread can override an earlier property, so search from right to left.
    function properties(n, keys) {
      const props = n.properties
      for (let i = props.length - 1; i >= 0; i--) {
        if (!room()) return
        const p = props[i],
          key = p.name && keyOf(p.name)
        if (key === undefined) {
          gaps.add("展開または計算したプロパティの対応が不明")
          if (keys.length) return
          continue
        }
        if (keys.length && key !== keys[0]) continue
        const rest = keys.slice(1)
        if (ts.isJsxAttribute(p)) {
          const v = p.initializer
          mark(p, "JSX の属性")
          if (v) follow(ts.isJsxExpression(v) ? v.expression : v, rest, "属性の値")
        } else if (ts.isPropertyAssignment(p)) follow(p.initializer, rest, "プロパティの値")
        else if (ts.isShorthandPropertyAssignment(p)) follow(p.name, rest, "省略記法の値")
        else gaps.add("プロパティの値が不明")
        if (keys.length) return
      }
      if (keys.length) gaps.add("対応するプロパティの指定が見つからない")
    }

    function follow(n, keys, kind) {
      if (!room()) return
      if (!n || !files.has(n.getSourceFile())) return gaps.add("入力の定義元が対象外または不明")
      if (kind) mark(n, kind)
      if (active.has(n)) return gaps.add("入力元の参照が循環している")
      // Revisit the same object for a different field, but avoid re-walking
      // a shared chain when several callers pass the same input onward.
      const key = JSON.stringify(keys)
      if (visited.get(n)?.has(key)) return
      if (!visited.has(n)) visited.set(n, new Set())
      visited.get(n).add(key)
      active.add(n)
      try {
        trace(ts.skipOuterExpressions(n), keys)
      } finally {
        active.delete(n)
      }
    }

    function trace(n, keys) {
      if (ts.isIdentifier(n) || namespace(n)) {
        const d = binding(n)
        if (!d && ts.isIdentifier(n) && n.text === "undefined" && !keys.length) return
        return follow(d, keys)
      }
      if (ts.isPropertyAccessExpression(n)) return follow(n.expression, [n.name.text, ...keys])
      if (ts.isElementAccessExpression(n)) {
        const k = n.argumentExpression
        if (!ts.isStringLiteralLike(k) && !ts.isNumericLiteral(k)) return gaps.add("動的な添字の参照先が不明")
        return follow(n.expression, [k.text, ...keys])
      }
      if (ts.isParameter(n) || ts.isBindingElement(n)) {
        mark(n, ts.isParameter(n) ? "仮引数" : "分割代入")
        if (n.initializer) follow(n.initializer, keys, "既定値")
        if (ts.isParameter(n)) return parameter(n, keys)
        const pat = n.parent
        const key = ts.isArrayBindingPattern(pat)
          ? String(pat.elements.indexOf(n))
          : keyOf(n.propertyName || n.name)
        if (n.dotDotDotToken || key === undefined) return gaps.add("分割代入の対応が不明")
        return follow(pat.parent, [key, ...keys])
      }
      if (ts.isVariableDeclaration(n)) {
        mark(n, fixed(n) ? "定数の宣言" : "変数の宣言")
        if (!fixed(n)) return gaps.add("再代入できる変数の入力元が不明")
        return follow(n.initializer, keys, "初期値")
      }
      if (ts.isExportAssignment(n)) return follow(n.expression, keys, "エクスポート元")
      if (ts.isObjectLiteralExpression(n) || ts.isJsxAttributes(n)) return properties(n, keys)
      if (ts.isArrayLiteralExpression(n)) {
        if (!keys.length) {
          for (const e of n.elements) {
            if (!room()) break
            follow(e, [], "配列の要素")
          }
        } else {
          const i = Number(keys[0])
          if (
            !Number.isInteger(i) ||
            String(i) !== keys[0] ||
            !n.elements[i] ||
            n.elements.slice(0, i + 1).some(ts.isSpreadElement)
          )
            return gaps.add("配列の要素の対応が不明")
          follow(n.elements[i], keys.slice(1), "配列の要素")
        }
        return
      }
      if (ts.isConditionalExpression(n)) {
        follow(n.whenTrue, keys, "条件が真のときの入力")
        return follow(n.whenFalse, keys, "条件が偽のときの入力")
      }
      if (ts.isBinaryExpression(n) && alternative.includes(n.operatorToken.kind)) {
        follow(n.left, keys, "左辺の入力")
        return follow(n.right, keys, "右辺の入力")
      }
      if (ts.isCallExpression(n)) return gaps.add("別の呼び出しの戻り値から先は不明")
      if (
        !keys.length &&
        (ts.isLiteralExpression(n) || [K.NullKeyword, K.TrueKeyword, K.FalseKeyword].includes(n.kind))
      )
        return
      gaps.add("入力式の参照先が不明")
    }

    for (const arg of call.arguments) {
      if (!room()) break
      follow(arg, [], "入力引数")
    }
    return { origins: [...origins.values()], gaps: [...gaps] }
  }
  inputs.callersOf = callersOf
  return inputs
}

module.exports = { createInputTracer }
