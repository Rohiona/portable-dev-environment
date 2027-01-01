"use strict"

// Resolve the local JSX edge again against the actual symbols. Slice inputs
// are a bounded reading list, not proof that two identifiers denote one value.
const ts = require("typescript")
const { createInputTracer } = require("./slice-inputs.cjs")

const only = (xs) => xs?.length === 1 ? xs[0] : undefined
function component(node) {
  for (let n = node; n; n = n.parent) {
    if (ts.isFunctionDeclaration(n) && ts.isSourceFile(n.parent) && n.name)
      return { fn: n, name: n.name }
    if (ts.isVariableDeclaration(n) && n.initializer && ts.isIdentifier(n.name) &&
        n.parent.flags & ts.NodeFlags.Const && ts.isVariableStatement(n.parent.parent) &&
        ts.isSourceFile(n.parent.parent.parent)) {
      const fn = ts.skipOuterExpressions(n.initializer)
      if (ts.isArrowFunction(fn) || ts.isFunctionExpression(fn)) return { fn, name: n.name }
    }
  }
}

// No project code, compiler plugins, filesystem resolution or installed declarations.
function traceEntry(text, file, spec) {
  const path = "/" + file
  const sf = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true)
  if (sf.parseDiagnostics.length) return null
  const host = {
    getSourceFile: f => f === path ? sf : undefined, fileExists: f => f === path,
    readFile: f => f === path ? text : undefined, getDefaultLibFileName: () => "lib.d.ts",
    getCurrentDirectory: () => "/", getCanonicalFileName: f => f, getNewLine: () => "\n",
    useCaseSensitiveFileNames: () => true,
  }
  const program = ts.createProgram([path], { noLib: true, noResolve: true, jsx: ts.JsxEmit.Preserve }, host)
  const checker = program.getTypeChecker()
  const line = n => sf.getLineAndCharacterOfPosition(n.getStart(sf)).line + 1
  const recorded = (n, kind) => spec.origins.some(x => x.kind === kind && x.line === line(n))
  const binding = n => only(checker.getSymbolAtLocation(n)?.declarations)
  const decisions = [], calls = []
  function visit(n) {
    if (ts.isCallExpression(n)) {
      if (line(n) === spec.decision) decisions.push(n)
      const callee = n.expression
      if (line(n) === spec.sink && (ts.isIdentifier(callee) ? callee.text :
          ts.isPropertyAccessExpression(callee) ? callee.name.text : null) === spec.op) calls.push(n)
    }
    ts.forEachChild(n, visit)
  }
  visit(sf)
  const decision = only(decisions), sink = only(calls)
  if (!decision || !sink || decision.arguments.length !== 1) return null
  const inner = component(decision)
  if (!inner || component(sink)?.fn !== inner.fn) return null
  const prop = ts.skipOuterExpressions(decision.arguments[0])
  const field = ts.isIdentifier(prop) && binding(prop)
  if (!field || !ts.isBindingElement(field) || field.dotDotDotToken ||
      field.parent !== inner.fn.parameters[0]?.name) return null
  const key = field.propertyName || field.name
  if (!ts.isIdentifier(key)) return null

  const jsx = only(createInputTracer(program, "/").callersOf(inner.fn))
  if (!jsx?.attributes || !recorded(jsx, "JSX の呼び出し元") ||
      jsx.attributes.properties.some(ts.isJsxSpreadAttribute)) return null
  const attr = only(jsx.attributes.properties.filter(p => p.name.text === key.text))
  const expr = attr?.initializer
  if (!expr || !ts.isJsxExpression(expr) || !expr.expression) return null
  const passed = ts.skipOuterExpressions(expr.expression)
  const local = ts.isIdentifier(passed) && binding(passed)
  if (!local || !ts.isVariableDeclaration(local) || !local.initializer ||
      !(local.parent.flags & ts.NodeFlags.Const) || !recorded(local, "定数の宣言")) return null
  const outer = component(jsx)
  if (!outer || outer.fn === inner.fn || component(local)?.fn !== outer.fn) return null
  const mod = checker.getSymbolAtLocation(sf)
  if (!mod) return null
  const exported = only(checker.getExportsOfModule(mod).filter(sym => {
    if (sym.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym)
    return sym === checker.getSymbolAtLocation(outer.name)
  }))
  if (!exported) return null

  const def = ts.skipOuterExpressions(local.initializer)
  const conditional = ts.isConditionalExpression(def)
  const value = conditional ? ts.skipOuterExpressions(def.whenFalse) : def
  if (!ts.isPropertyAccessExpression(value) || !ts.isIdentifier(value.expression)) return null
  const input = binding(value.expression)
  if (!input || !ts.isBindingElement(input) || input.dotDotDotToken ||
      input.parent !== outer.fn.parameters[0]?.name) return null
  const propKey = input.propertyName || input.name
  if (!ts.isIdentifier(propKey)) return null
  return {
    entry: outer.name.text, exportedAs: exported.name, entryStart: line(outer.fn),
    entryBody: line(outer.fn.body),
    read: line(local), input: propKey.text + "." + value.name.text, conditional,
    forward: line(jsx), attr: key.text + "={" + passed.text + "}",
    inner: inner.name.text, innerStart: line(inner.fn), decision: spec.decision, sink: spec.sink,
  }
}

module.exports = { traceEntry }

if (require.main === module) {
  const { text, file, spec } = JSON.parse(require("node:fs").readFileSync(0, "utf8"))
  process.stdout.write(JSON.stringify(traceEntry(text, file, spec)))
}
