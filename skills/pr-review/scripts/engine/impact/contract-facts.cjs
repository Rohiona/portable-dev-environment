"use strict"
const ts = require("typescript")
const { walk, expr, clean } = require("./context.cjs")
const { scanner, fnName, nearest, testFile } = require("./contract-ports.cjs")
const { standard } = require("./guard-predicate.cjs")

// Capture input partitions without assigning expected behaviour to them.
function conditions(ctx, fn, tools) {
  const { site, key, resolve } = tools
  const rows = []
  function add(node, kind, value) {
    rows.push({ id:key(node), kind, site:site(node), value:clean(value).slice(0,180) })
  }
  walk(fn.body, (n) => {
    if (ts.isFunctionLike(n)) return false
    if (ts.isIfStatement(n) || ts.isConditionalExpression(n))
      add(n,"condition",n.condition || n.expression)
    if (ts.isReturnStatement(n) && n.expression) add(n,"return",n.expression)
    if (ts.isCallExpression(n)) {
      const callee = expr(n.expression)
      if (resolve(callee) === fn) add(n,"recursion",n)
      if (ts.isPropertyAccessExpression(callee) && ts.isIdentifier(callee.expression) &&
          standard(ctx, callee.expression) && standard(ctx, callee.name)) {
        const pair = callee.expression.text + "." + callee.name.text
        if (pair === "Array.isArray") add(n,"array",n)
        if (["Object.entries","Object.keys","Object.values"].includes(pair)) add(n,"properties",n)
      }
    }
    if (ts.isBinaryExpression(n) && (ts.isPropertyAccessExpression(n.left) && n.left.name.text === "length") &&
        ts.isNumericLiteral(n.right)) add(n,"length",n)
  })
  return rows
}

function scan(ctx, rows = []) {
  const tools = scanner(ctx)
  const { byId, register, site, key, ports } = tools
  const ranges = require("./range-contracts.cjs").scan(ctx)
  const wires = require("./wire-contracts.cjs").scan(ctx).filter((w) => !testFile(w.site.file))
  const referenced = new Set([...wires.flatMap((w) => [w.owner, w.receiver && w.receiver.file + "@" + w.receiver.start]), ...ranges.flatMap((r) => [r.owner, r.consumer])])
  referenced.delete(null)
  for (const id of byId.keys()) referenced.delete(id)
  if (referenced.size) {
    for (const sf of ctx.program.getSourceFiles()) {
      if (!ctx.local(sf)) continue
      walk(sf,(n) => {
        if (ts.isFunctionLike(n) && n.body && referenced.has(key(n))) register(n)
      })
    }
  }
  const sharedMembers = require("./shared-member.cjs").scan(ctx, tools)
  const tests = require("./assertions.cjs").scan(ctx, [...byId.values()], register, rows)
  for (const fn of byId.values()) {
    const parent = nearest(fn)
    if (parent) register(parent)
  }
  const symbols = []
  for (const [id, fn] of byId) {
    const parent = nearest(fn)
    const owner = ts.isVariableDeclaration(fn.parent) ? fn.parent : fn
    symbols.push({id, name:fnName(fn), site:site(fn), declaration:site(owner), changed:ctx.hit(fn),
      parent:parent ? key(parent) : null,
      params:fn.parameters.map((p) => ({site:site(p),name:clean(p.name).slice(0,100),
        type:clean(p.type).slice(0,180),optional:!!p.questionToken, fallback:clean(p.initializer).slice(0,100)})),
      returns:clean(fn.type).slice(0,180),conditions:conditions(ctx,fn,tools)})
  }
  const scope = ctx.program.getSourceFiles().filter((sf) => ctx.local(sf) && testFile(ctx.file(sf)))
  const testFiles = scope.map((sf) => ({file:ctx.file(sf),parsed:sf.parseDiagnostics.length===0}))
  const guardPairs = require("./guard-pairs.cjs").scan(ctx)
  return {symbols, ports, wires, ranges, guardPairs, sharedMembers, ...tests, testFiles}
}

module.exports = { scan }
