"use strict"

// Adapt just two read → transform → conditional write ranges to the ordinary
// function comparator. No guest code or caller-supplied expression runs here.
const ts = require("typescript")
const { binding } = require("../compare-functions.cjs")
const { check, record } = require("../probe.cjs")
const K = ts.SyntaxKind
const casts = new Set(["String", "Number", "Boolean", "parseInt", "parseFloat", "isFinite", "isNaN"])
const staticCalls = new Set([
  "Number.isFinite", "Number.isNaN", "Number.isInteger", "Number.isSafeInteger",
  "Number.parseInt", "Number.parseFloat", "Math.round", "Math.trunc", "Math.ceil",
  "Math.floor", "Math.abs", "Math.max", "Math.min",
])

function owner(s) {
  if (ts.isFunctionDeclaration(s) && s.body) return s
  if (!ts.isVariableStatement(s) || !(s.declarationList.flags & ts.NodeFlags.Const) ||
      s.declarationList.declarations.length !== 1) return
  const d = s.declarationList.declarations[0]
  if (d.initializer && (ts.isArrowFunction(d.initializer) || ts.isFunctionExpression(d.initializer))) return d
}

function field(n) {
  if (ts.isPropertyAccessExpression(n) && ts.isIdentifier(n.name)) return n.name.text
  check(ts.isElementAccessExpression(n) && ts.isStringLiteralLike(n.argumentExpression), "dynamic field")
  return n.argumentExpression.text
}

function declaration(n) {
  check(ts.isVariableStatement(n) && n.declarationList.flags & ts.NodeFlags.Const &&
    n.declarationList.declarations.length === 1, "expected single const")
  const d = n.declarationList.declarations[0]
  check(ts.isIdentifier(d.name) && d.initializer, "expected initialized identifier")
  return d
}

function analyze({ source, resolve, writes }, fn, spec) {
  const line = p => source.getLineAndCharacterOfPosition(p).line + 1
  const statements = fn.body.statements.filter(s =>
    line(s.getStart(source)) <= spec.to && line(s.end - 1) >= spec.from)
  check(statements.length >= 3 && statements.length <= 6 &&
    line(statements[0].getStart(source)) === spec.from && line(statements.at(-1).end - 1) === spec.to,
    "block coordinates do not match")
  const steps = statements.slice(0, -1).map(declaration)
  const guard = statements.at(-1)
  check(ts.isIfStatement(guard) && !guard.elseStatement, "expected a guarded write")
  let body = guard.thenStatement
  if (ts.isBlock(body) && body.statements.length === 1) body = body.statements[0]
  check(ts.isExpressionStatement(body) && ts.isBinaryExpression(body.expression) &&
    body.expression.operatorToken.kind === K.EqualsToken, "expected single assignment")
  const { left, right } = body.expression

  function bound(id) {
    check(id && ts.isIdentifier(id), "expected identifier")
    const symbol = resolve(id)
    if (!symbol || (id.text === "undefined" && !symbol.declarations?.length)) return
    check(symbol.declarations?.length === 1, "ambiguous binding")
    return symbol.declarations[0]
  }
  function helper(id) {
    const d = bound(id)
    check(d && !writes.has(d), "missing helper")
    if (ts.isImportSpecifier(d) || ts.isImportClause(d)) {
      check(!d.isTypeOnly && (!ts.isImportSpecifier(d) || !d.parent.parent.isTypeOnly), "type-only helper")
      return
    }
    const top = ts.isVariableDeclaration(d) ? d.parent.parent : d
    check(top.parent === source && owner(top) === d, "local or unknown helper")
    const local = d.initializer || d
    check(!local.asteriskToken && !local.modifiers?.some(m => m.kind === K.AsyncKeyword), "async helper")
    function readonly(n) {
      if (ts.isTypeNode(n)) return
      check(!ts.isAssignmentTarget(n) && !ts.isDeleteExpression(n) && !ts.isNewExpression(n) &&
        !ts.isExpressionStatement(n) && !ts.isTaggedTemplateExpression(n), "helper side effects")
      ts.forEachChild(n, readonly)
    }
    readonly(local.body)
  }

  const first = steps[0].initializer
  let input, key
  if (ts.isCallExpression(first)) {
    check(first.arguments.length === 2 && ts.isStringLiteralLike(first.arguments[1]), "expected keyed read")
    helper(first.expression)
    input = first.arguments[0]
    key = first.arguments[1].text
  } else {
    key = field(first)
    input = first.expression
  }
  const dest = field(left), output = left.expression
  const reader = bound(input), writer = bound(output)
  check(reader && fn.parameters.includes(reader) && !reader.dotDotDotToken && !writes.has(reader),
    "expected unmodified input parameter")
  // Only the selected assignment is observed. Never evaluate pre-existing
  // properties or read their values into the empty destination.
  check(writer && writer !== reader && (fn.parameters.includes(writer) && !writer.dotDotDotToken ||
    ts.isVariableDeclaration(writer) && writer.parent.parent.parent === fn.body &&
    writer.end <= statements[0].pos && declaration(writer.parent.parent) === writer &&
    ts.isObjectLiteralExpression(ts.skipOuterExpressions(writer.initializer))),
    "expected separate output parameter or object literal")
  for (const name of [key, dest]) check(name && !["__proto__", "prototype", "constructor"].includes(name),
    "unsupported field")
  for (const id of [input, output]) check(/^[$A-Z_a-z][$\w]*$/.test(id.text), "unsupported binding")

  // Check references in their original lexical scope. Copying an unbound
  // local into a new top-level function could silently select a different API.
  const locals = new Set()
  function expression(n, used) {
    const visit = child => expression(child, used)
    if (ts.isIdentifier(n)) {
      const d = bound(n)
      if (!d && ["undefined", "NaN", "Infinity"].includes(n.text)) return
      check(locals.has(d), "external state")
      used.add(d)
    } else if (ts.isStringLiteralLike(n) || ts.isNumericLiteral(n) ||
        [K.TrueKeyword, K.FalseKeyword, K.NullKeyword].includes(n.kind)) return
    else if (ts.isParenthesizedExpression(n) || ts.isAsExpression(n) || ts.isNonNullExpression(n) ||
        ts.isTypeOfExpression(n)) visit(n.expression)
    else if (ts.isPrefixUnaryExpression(n) && [K.PlusToken, K.MinusToken, K.ExclamationToken].includes(n.operator))
      visit(n.operand)
    else if (ts.isConditionalExpression(n)) {
      visit(n.condition)
      visit(n.whenTrue)
      visit(n.whenFalse)
    } else if (ts.isBinaryExpression(n) && !ts.isAssignmentOperator(n.operatorToken.kind) &&
        n.operatorToken.kind !== K.CommaToken) {
      visit(n.left)
      visit(n.right)
    } else if (ts.isCallExpression(n)) {
      const callee = n.expression
      if (ts.isIdentifier(callee)) {
        if (casts.has(callee.text)) check(!bound(callee), "shadowed builtin")
        else helper(callee)
      } else {
        check(ts.isPropertyAccessExpression(callee), "dynamic call")
        const obj = callee.expression
        if (["trim", "toUpperCase", "toLowerCase", "startsWith", "endsWith"].includes(callee.name.text)) visit(obj)
        else check(!bound(obj) && staticCalls.has(obj.text + "." + callee.name.text), "unsupported call")
      }
      n.arguments.forEach(visit)
    } else check(false, "unsupported expression")
  }
  for (let i = 0; i < steps.length; i++) {
    if (i) {
      const used = new Set()
      expression(steps[i].initializer, used)
      check(used.has(steps[i - 1]), "disconnected transformation")
    }
    locals.add(steps[i])
  }
  for (const expr of [guard.expression, right]) {
    const used = new Set()
    expression(expr, used)
    check(used.has(steps.at(-1)), "unrelated condition or value")
  }
  return { statements, reader, writer, key, dest, input: input.text, output: output.text }
}

module.exports = function blockPair(input) {
  const { left, right, files, cases } = input
  check(Object.keys(input).every(k => ["left", "right", "files", "available", "configs", "cases"].includes(k)))
  for (const s of [left, right]) check(record(s) && Object.keys(s).length === 4 &&
    typeof s.name === "string" && typeof s.file === "string" && Object.hasOwn(files, s.file) &&
    Number.isInteger(s.from) && Number.isInteger(s.to) && s.from > 0 && s.from <= s.to)
  check(left.file === right.file && left.name === right.name &&
    (left.to < right.from || right.to < left.from), "expected separate blocks in one function")
  check(Array.isArray(cases) && cases.length && cases.every(c =>
    record(c) && Object.keys(c).length === 1 && Array.isArray(c.args) && c.args.length === 1))
  const file = left.file, state = binding(file, files[file])
  const owners = state.source.statements.map(owner).filter(d => d?.name?.text === left.name)
  check(owners.length === 1, "missing or ambiguous function")
  const fn = owners[0].initializer || owners[0]
  check(ts.isBlock(fn.body), "expected a function body")
  const [a, b] = [left, right].map(s => analyze(state, fn, s))
  check(a.reader === b.reader && a.writer === b.writer, "different inputs or destinations")

  let serial = 0
  function fresh() {
    let name
    do { name = "__review_block_" + serial++ } while (state.source.identifiers.has(name))
    return name
  }
  const printer = ts.createPrinter({ removeComments: true })
  const arg = fresh()
  function wrapper({ statements, input, output, key, dest }) {
    const field = JSON.stringify(dest)
    const body = statements.map(s => printer.printNode(ts.EmitHint.Unspecified, s, state.source)).join("\n")
    return `function ${fresh()}(${arg}) {
      const ${input} = { [${JSON.stringify(key)}]: ${arg} };
      const ${output} = { __proto__: null };
      ${body}
      if (!(${field} in ${output})) return { written: false };
      if (${output}[${field}] === void 0) return { written: true, undefinedValue: true };
      return { written: true, value: ${output}[${field}] };
    }`
  }
  const text = files[file] + "\n" + wrapper(a) + "\n" + wrapper(b) + "\n"
  const generated = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true)
  check(!generated.parseDiagnostics.length, "invalid synthetic function")
  const line = p => generated.getLineAndCharacterOfPosition(p).line + 1
  const refs = generated.statements.slice(-2).map(s => {
    check(ts.isFunctionDeclaration(s) && s.getStart() >= files[file].length)
    return { file, name: s.name.text, from: line(s.getStart()), to: line(s.end - 1) }
  })
  return { ...input, files: { ...files, [file]: text }, left: refs[0], right: refs[1] }
}
