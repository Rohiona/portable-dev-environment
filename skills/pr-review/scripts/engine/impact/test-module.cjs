"use strict"

const ts = require("typescript")
const { expr, line, walk } = require("./context.cjs")
const { isConst, member, pathBinding, property } = require("./decisions.cjs")
const { testFile } = require("./contract-ports.cjs")
const K = ts.SyntaxKind

// A helper may perform setup, but must have one unconditional result.
const setup = (s) => ts.isVariableStatement(s) || ts.isExpressionStatement(s) || ts.isDeclarationStatement(s)
function loaderSetup(s) {
  if (ts.isBlock(s)) return s.statements.every(loaderSetup)
  if (ts.isIfStatement(s)) return loaderSetup(s.thenStatement) && (!s.elseStatement || loaderSetup(s.elseStatement))
  return setup(s) || ts.isEmptyStatement(s)
}
function returned(fn) {
  if (!fn?.body || fn.asteriskToken || !ts.isFunctionLike(fn)) return
  if (!ts.isBlock(fn.body)) return expr(fn.body)
  const statements = fn.body.statements, last = statements.at(-1)
  if (last && ts.isReturnStatement(last) && statements.slice(0, -1).every(loaderSetup)) return expr(last.expression)
}

function create(ctx, runner) {
  const { checker } = ctx
  const site = (n, kind) => ({ file:ctx.file(n), line:line(n), end:line(n,true), start:n.getStart(), kind })
  const indexed = new WeakMap()
  // Index writes by declaration, including destructuring, updates and writes
  // through member access. A same-spelled binding in another scope is distinct.
  function writes(d) {
    const file = d.getSourceFile()
    if (!indexed.has(file)) {
      const refs = new Map()
      walk(file, (n) => {
        if (!(ts.isIdentifier(n) || member(n))) return
        let outer = n
        while (ts.isOuterExpression(outer.parent)) outer = outer.parent
        if (!ts.isAssignmentTarget(outer) && !ts.isDeleteExpression(outer.parent)) return
        let root = n
        while (member(root)) root = expr(root.expression)
        if (!ts.isIdentifier(root)) return
        const decl = ctx.declaration(root)
        if (!decl) return
        if (!refs.has(decl)) refs.set(decl, [])
        refs.get(decl).push(outer)
      })
      indexed.set(file, refs)
    }
    return indexed.get(file).get(d) || []
  }

  // The hook must be registered directly in an enclosing suite or at
  // module scope. A write in another test, nested callback or branch cannot
  // establish the value used here.
  function hookAssignment(d, use) {
    const refs = writes(d)
    if (d.initializer || !(d.parent.flags & ts.NodeFlags.Let) || refs.length !== 1) return
    const target = refs[0], assign = target.parent
    if (!ts.isIdentifier(target) || !ts.isBinaryExpression(assign) ||
        assign.left !== target || assign.operatorToken.kind !== K.EqualsToken) return
    const fn = ts.findAncestor(assign, ts.isFunctionLike)
    if (!fn || fn.asteriskToken || !fn.modifiers?.some((m) => m.kind === K.AsyncKeyword)) return
    if (ts.isBlock(fn.body)) {
      const stmt = assign.parent
      if (!ts.isExpressionStatement(stmt) || stmt.parent !== fn.body ||
          !fn.body.statements.slice(0, fn.body.statements.indexOf(stmt)).every(setup)) return
    } else if (expr(fn.body) !== assign) return
    const hook = fn.parent
    if (!ts.isCallExpression(hook) || hook.arguments[0] !== fn || ts.isOptionalChain(hook) ||
        !/^(beforeEach|beforeAll)$/.test(runner(ctx, expr(hook.expression)))) return
    const stmt = hook.parent, scope = stmt.parent
    if (!ts.isExpressionStatement(stmt) || !(ts.isBlock(scope) || ts.isSourceFile(scope)) ||
        !scope.statements.slice(0, scope.statements.indexOf(stmt)).every(setup)) return
    // Capturing the value in the suite body would run before the hook.
    const test = ts.findAncestor(use, ts.isFunctionLike)?.parent
    if (!test || !ts.isCallExpression(test) || !ts.findAncestor(test, (a) => a === scope) ||
        !/^(it|fit|xit|test|xtest)$/.test(runner(ctx, expr(test.expression)))) return
    if (ts.isBlock(scope)) {
      const suite = scope.parent.parent
      if (!ts.isCallExpression(suite) || suite.arguments[1] !== scope.parent ||
          !/^(describe|suite|fdescribe)$/.test(runner(ctx, expr(suite.expression)))) return
    }
    return assign
  }

  // Resolve the module *literal* in the actual import expression. An annotation,
  // assertion or inferred return type is never sufficient to establish a path.
  function exported(call, name, via) {
    if (!ts.isCallExpression(call) || ts.isOptionalChain(call)) return
    const callee = expr(call.expression)
    if (ts.isIdentifier(callee)) {
      const d = ctx.declaration(callee)
      if (!d || d.getSourceFile() !== call.getSourceFile() || writes(d).length) return
      const fn = isConst(d) && ts.isIdentifier(d.name) && d.end < call.getStart() ? expr(d.initializer) : d
      let value = returned(fn)
      if (!value) return
      via.push(site(fn, "helper"))
      if (ts.isAwaitExpression(value)) value = expr(value.expression)
      call = value
    }
    if (!ts.isCallExpression(call) || call.expression.kind !== K.ImportKeyword || call.arguments.length !== 1) return
    const src = call.arguments[0]
    if (!ts.isStringLiteralLike(src) || !/^\.\.?\//.test(src.text)) return
    const mod = checker.getSymbolAtLocation(src)
    const file = ctx.single(mod)
    if (!ctx.local(file) || !ts.isSourceFile(file) || file.parseDiagnostics.length || testFile(ctx.file(file))) return
    let symbol = checker.getExportsOfModule(mod).find((s) => s.name === name)
    // Require an explicit export. Ambiguous star re-exports can otherwise
    // resolve to the first candidate even in an invalid program.
    if (!symbol || !mod.exports?.has(symbol.escapedName)) return
    if (symbol.flags & ts.SymbolFlags.Alias) {
      if (checker.getTypeOnlyAliasDeclaration(symbol)) return
      symbol = checker.getAliasedSymbol(symbol)
    }
    const d = ctx.single(symbol)
    if (!ctx.local(d) || d.getSourceFile().parseDiagnostics.length || testFile(ctx.file(d)) || writes(d).length) return
    const fn = isConst(d) ? expr(d.initializer) : d
    if (!fn?.body || !ts.isFunctionLike(fn)) return
    via.push(site(call, "import"))
    return { fn, via }
  }

  return function resolve(node) {
    const via = [], file = node.getSourceFile()
    let value = expr(node), name
    while (value && via.length < 8) {
      if (member(value)) {
        if (name != null || ts.isOptionalChain(value)) return
        name = property(value)
        if (name == null) return
        value = expr(value.expression)
      }
      if (ts.isAwaitExpression(value) && name != null) return exported(expr(value.expression), name, via)
      if (!ts.isIdentifier(value)) return
      const decl = ctx.declaration(value)
      const binding = pathBinding(decl)
      if (!binding || binding.d.getSourceFile() !== file || !ts.isVariableDeclaration(binding.d)) return
      const { d, parts } = binding
      if (isConst(d)) {
        if (d.end > value.pos || parts.length > 1 || (parts.length && name != null) || writes(decl).length) return
        name ??= parts[0]
        via.push(site(d, "binding"))
        value = expr(d.initializer)
      } else {
        if (parts.length || name == null) return
        const assign = hookAssignment(d, value)
        if (!assign) return
        via.push(site(assign, "assignment"))
        value = expr(assign.right)
      }
    }
  }
}

module.exports = { create }
