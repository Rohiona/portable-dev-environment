"use strict"

// Bind test-side replacements without loading the test, dependencies, or a tsconfig.
// A factory we cannot reduce to a fixture or a recorder remains executable logic.
const ts = require("typescript")
const outer = n => n && ts.skipOuterExpressions(n)
const string = n => n && ts.isStringLiteralLike(n) ? n.text : undefined
const key = n => ts.isPropertyAccessExpression(n) ? n.name.text :
  ts.isElementAccessExpression(n) ? string(outer(n.argumentExpression)) : undefined
const write = n => ts.isBinaryExpression(n) && ts.isAssignmentOperator(n.operatorToken.kind)
const globals = new Set(["global", "globalThis", "window", "self", "document", "navigator", "location",
  "history", "localStorage", "sessionStorage", "fetch", "console", "performance", "Date", "Math", "URL"])
const registrations = new Set(["mock", "doMock", "setMock", "unstable_mockModule"])
const overrides = /^(mockImplementation|mockReturnValue|mockReturnThis|mockResolvedValue|mockRejectedValue|mockReset|withImplementation)(Once)?$/

function bind(sf) {
  const host = {
    getSourceFile: f => f === sf.fileName ? sf : undefined, fileExists: f => f === sf.fileName,
    readFile: f => f === sf.fileName ? sf.text : undefined, getDefaultLibFileName: () => "lib.d.ts",
    getCurrentDirectory: () => "/", getCanonicalFileName: f => f, getNewLine: () => "\n",
    useCaseSensitiveFileNames: () => true,
  }
  const checker = ts.createProgram([sf.fileName], { allowJs: true, noLib: true, noResolve: true }, host)
    .getTypeChecker()
  const symbol = n => checker.getSymbolAtLocation(n)
  const decl = n => symbol(n)?.declarations?.[0]
  const add = (base, member) => base && ({module: base.module, parts: [...base.parts, member]})
  const ref = (module, ...parts) => ({module, parts})
  const memo = new Map()
  function origin(expr) {
    const n = outer(expr)
    if (!n) return
    if (!memo.has(n)) {
      memo.set(n, undefined) // Stop alias cycles.
      memo.set(n, resolve(n))
    }
    return memo.get(n)
  }
  function resolve(n) {
    if (ts.isIdentifier(n)) {
      const d = decl(n)
      if (!d) {
        if (n.text === "jest") return ref("@jest/globals", "jest")
        if (globals.has(n.text)) return ref("@global", n.text)
        return
      }
      if (ts.isImportSpecifier(d) || ts.isNamespaceImport(d) || ts.isImportClause(d)) {
        const name = ts.findAncestor(d, ts.isImportDeclaration)?.moduleSpecifier?.text
        if (ts.isNamespaceImport(d)) return ref(name)
        return ref(name, ts.isImportClause(d) ? "default" : (d.propertyName || d.name).text)
      }
      if (ts.isImportEqualsDeclaration(d)) return ref(string(d.moduleReference.expression))
      if (ts.isVariableDeclaration(d)) return origin(d.initializer)
      if (ts.isBindingElement(d) && ts.isObjectBindingPattern(d.parent))
        return add(origin(d.parent.parent.initializer), (d.propertyName || d.name).text)
    }
    if (ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n))
      return add(origin(n.expression), key(n))
    if (ts.isAwaitExpression(n)) return origin(n.expression)
    if (!ts.isCallExpression(n)) return
    const callee = outer(n.expression)
    if (callee.kind === ts.SyntaxKind.ImportKeyword ||
        (ts.isIdentifier(callee) && callee.text === "require" && !decl(callee)))
      return ref(string(outer(n.arguments[0])))
    const method = jestMethod(callee)
    if (method === "mocked") return origin(n.arguments[0])
    if (method === "requireActual" || method === "requireMock") return ref(string(outer(n.arguments[0])))
    if (method === "spyOn")
      return add(origin(n.arguments[0]), string(outer(n.arguments[1])))
    if (overrides.test(key(callee))) return origin(callee.expression)
    if (registrations.has(method)) return ref("@jest/globals", "jest")
    if (key(callee) === "bind") return origin(callee.expression)
  }
  function jestMethod(n) {
    const target = origin(n)
    if (target?.module === "@jest/globals" && target.parts[0] === "jest" && target.parts.length === 2)
      return target.parts[1] || "?"
  }
  return {symbol, decl, origin, jestMethod}
}

// Only a direct parameter return is identity. Returning part of an argument,
// a named fixture, or a wrapped value can change the tested result.
function passthrough(expr, factory) {
  function output(fn) {
    if (!fn || !(ts.isArrowFunction(fn) || ts.isFunctionExpression(fn) || ts.isMethodDeclaration(fn))) return null
    if (!ts.isBlock(fn.body)) return outer(fn.body)
    if (!fn.body.statements.length) return
    const [s] = fn.body.statements
    return fn.body.statements.length === 1 && ts.isReturnStatement(s) ? outer(s.expression) : null
  }
  function direct(fn) {
    const value = output(fn)
    if (!value) return value === undefined
    if (value.kind === ts.SyntaxKind.NullKeyword) return true
    return ts.isIdentifier(value) && (value.text === "undefined" ||
      fn.parameters.some(p => ts.isIdentifier(p.name) && p.name.text === value.text && !p.dotDotDotToken))
  }
  const result = factory ? output(expr) : expr
  if (!result) return false
  return ts.isObjectLiteralExpression(result) ?
    result.properties.length > 0 && result.properties.every(p => direct(ts.isPropertyAssignment(p) ? outer(p.initializer) : p))
    : direct(result)
}

function classify(expr, {decl, jestMethod}) {
  let observer = false, fixture = false
  function parameter(node) {
    let n = outer(node)
    while (ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n) && key(n))
      n = outer(n.expression)
    if (!ts.isIdentifier(n)) return false
    const d = decl(n)
    return d && ts.isParameter(d) && d.pos >= expr.pos && d.end <= expr.end
  }
  function simple(node) {
    const n = outer(node)
    if (!n || parameter(n)) return true
    if (ts.isLiteralExpression(n) || [ts.SyntaxKind.TrueKeyword, ts.SyntaxKind.FalseKeyword,
        ts.SyntaxKind.NullKeyword].includes(n.kind)) {
      fixture = true
      return true
    }
    if (ts.isIdentifier(n)) return n.text === "undefined" && !decl(n)
    if (ts.isFunctionExpression(n) || ts.isArrowFunction(n) || ts.isMethodDeclaration(n))
      return n.parameters.every(p => !p.initializer) && simple(n.body)
    if (ts.isBlock(n)) return n.statements.every(simple)
    if (ts.isExpressionStatement(n) || ts.isReturnStatement(n)) return simple(n.expression)
    if (ts.isObjectLiteralExpression(n)) return n.properties.every(p => !ts.isComputedPropertyName(p.name || p)
      && (ts.isMethodDeclaration(p) ? simple(p) : ts.isPropertyAssignment(p) && simple(p.initializer)))
    if (ts.isArrayLiteralExpression(n)) return n.elements.every(simple)
    // A fixed host response is input. It still counts as a replacement if
    // it supplies a value attributed to an application dependency.
    if (ts.isCallExpression(n) && overrides.test(key(n.expression)) &&
        ts.isCallExpression(n.expression.expression) &&
        jestMethod(n.expression.expression.expression) === "fn" && !n.expression.expression.arguments.length)
      return n.arguments.every(simple)
    if (ts.isCallExpression(n) && jestMethod(n.expression) === "fn" && n.arguments.length)
      return n.arguments.every(simple)
    if (write(n) && n.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
        ts.isIdentifier(n.left) && parameter(n.right) ||
        ts.isCallExpression(n) && (jestMethod(n.expression) === "fn" ||
          key(n.expression) === "push" && ts.isIdentifier(n.expression.expression)
          && n.arguments.length && n.arguments.every(parameter))) {
      observer = true
      return true
    }
    return false
  }
  if (!expr || !simple(expr) || observer && fixture) return "logic"
  const output = outer(ts.isArrowFunction(expr) ? expr.body : expr)
  if (ts.isObjectLiteralExpression(output) && !output.properties.length) return "inert"
  return observer ? "observer" : "input"
}

// An assertion can read state computed by a mock through a test helper's return.
// Record this separately from plain capture of the implementation's arguments.
function exportsState(expr, {symbol}, reads) {
  if (!expr) return false
  function written(n) {
    const increment = ts.isPostfixUnaryExpression(n) || ts.isPrefixUnaryExpression(n) &&
      [ts.SyntaxKind.PlusPlusToken, ts.SyntaxKind.MinusMinusToken].includes(n.operator)
    let target = write(n) ? outer(n.left) : increment ? outer(n.operand) : null
    while (target && (ts.isPropertyAccessExpression(target) || ts.isElementAccessExpression(target)))
      target = outer(target.expression)
    if (target && ts.isIdentifier(target) && reads.get(symbol(target))
        ?.some(pos => pos < expr.pos || pos > expr.end)) return true
    return ts.forEachChild(n, written)
  }
  return !!written(expr)
}

function extract(text, path = "case.test.tsx") {
  const sf = ts.createSourceFile("/" + path, text, ts.ScriptTarget.Latest, true)
  if (sf.parseDiagnostics.length) return {mocks: [], gaps: ["テストの構文を解析できません。"]}
  const api = bind(sf), {origin, jestMethod, decl, symbol} = api
  const mocks = [], gaps = new Set(), reads = new Map(), values = []
  const line = n => sf.getLineAndCharacterOfPosition(n.getStart(sf)).line + 1
  const gap = n => gaps.add(line(n) + "行の模擬先を特定できません。")
  function record(n, kind, target, expr) {
    if (!target?.module || target.parts.includes(undefined)) return gap(n)
    const member = target.parts.join(".")
    const behavior = kind === "spyOn" ? "observer" : classify(outer(expr), api)
    const row = {module: target.module, line: line(n), kind, behavior}
    if (kind === "spyOn" || behavior === "input" &&
        passthrough(outer(expr), registrations.has(kind) && kind !== "setMock")) row.passthrough = true
    if (member) row.member = member
    mocks.push(row)
    if (behavior === "logic" && expr) values.push([row, expr])
  }
  function replace(n, kind, obj, prop, value) {
    const target = origin(obj)
    if (!target) return gap(n)
    record(n, kind, {...target, parts: [...target.parts, prop]}, value)
  }
  function call(n) {
    const fn = outer(n.expression), method = jestMethod(fn)
    const [a, b, c] = n.arguments
    if (registrations.has(method))
      record(n, method, {module: string(outer(a)), parts: []}, b)
    else if (method === "spyOn" || method === "replaceProperty")
      replace(n, method, a, string(outer(b)), method === "spyOn" ? undefined : c)
    else if (method === "?" || method === "enableAutomock" || method === "autoMockOn")
      gap(n)
    else if (key(fn) && ts.isIdentifier(fn.expression) &&
             ["Object", "Reflect"].includes(fn.expression.text) && !decl(fn.expression) && origin(a)) {
      if (["defineProperty", "set"].includes(key(fn))) replace(n, key(fn), a, string(outer(b)), c)
      if (["assign", "defineProperties"].includes(key(fn))) record(n, key(fn), origin(a))
    } else if (overrides.test(key(fn)) && origin(fn.expression)) {
      record(n, key(fn), origin(fn.expression), a)
    }
  }
  function visit(n) {
    if (ts.isCallExpression(n)) call(n)
    if (write(n) && origin(n.left)) record(n, "assign", origin(n.left), n.right)
    if (ts.isIdentifier(n) && !(write(n.parent) && n.parent.left === n) && decl(n) !== n.parent) {
      const s = symbol(n)
      if (s) {
        if (!reads.has(s)) reads.set(s, [])
        reads.get(s).push(n.pos)
      }
    }
    ts.forEachChild(n, visit)
  }
  visit(sf)
  for (const [row, expr] of values) if (exportsState(expr, api, reads)) row.derived = true
  return {mocks, gaps: [...gaps]}
}

module.exports = {extract, bind}
