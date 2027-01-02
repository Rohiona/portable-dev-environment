"use strict"

const ts = require("typescript")
const { expr, walk } = require("../impact/context.cjs")
const { fn } = require("./syntax.cjs")

const libraries = new Set(["jotai", "jotai/vanilla", "jotai/react", "react"])

// Missing npm modules can share a single aliased symbol in the compiler.
// Match each original import declaration, including namespace and local aliases.
function imports(files, checker) {
  const names = new Map()
  for (const sf of files) {
    for (const statement of sf.statements) {
      if (!ts.isImportDeclaration(statement) || !libraries.has(statement.moduleSpecifier.text)) continue
      const clause = statement.importClause
      if (!clause || clause.isTypeOnly) continue
      const lib = statement.moduleSpecifier.text.split("/")[0]
      if (clause.name) names.set(clause, [lib, "*"])
      const bindings = clause.namedBindings
      if (!bindings) continue
      if (ts.isNamespaceImport(bindings)) names.set(bindings, [lib, "*"])
      else for (const item of bindings.elements) {
        if (!item.isTypeOnly) names.set(item, [lib, (item.propertyName || item.name).text])
      }
    }
  }
  return (call) => {
    if (!ts.isCallExpression(call)) return
    const callee = expr(call.expression)
    const prop = ts.isPropertyAccessExpression(callee)
    const decl = checker.getSymbolAtLocation(prop ? callee.expression : callee)?.declarations?.[0]
    const [lib, method] = names.get(decl) || []
    if (lib && prop === (method === "*")) return lib + "." + (prop ? callee.name.text : method)
  }
}

function setters({ localDecl, resolve }, bound) {
  const returns = new WeakMap()
  function values(f) {
    if (returns.has(f)) return returns.get(f)
    const out = []
    if (!ts.isBlock(f.body)) out.push(f.body)
    else walk(f.body, (n) => {
      if (fn(n)) return false
      if (ts.isReturnStatement(n) && n.expression) out.push(n.expression)
    })
    returns.set(f, out)
    return out
  }
  // A setter can be returned from a hook, or stored under a local alias.
  // Limit each search independently so a cyclic branch cannot poison a cache.
  return (expression) => {
    const seen = new Set(), targets = new Set()
    function visit(value) {
      const e = expr(value)
      if (!e || seen.has(e) || seen.size > 16) return
      seen.add(e)
      if (bound.has(e)) targets.add(bound.get(e))
      else if (ts.isIdentifier(e)) {
        const d = localDecl(e)
        if (bound.has(d)) targets.add(bound.get(d))
        else if (d && ts.isVariableDeclaration(d)) visit(d.initializer)
      } else if (ts.isCallExpression(e)) {
        for (const f of resolve(e.expression)) for (const v of values(f)) visit(v)
      } else if (ts.isConditionalExpression(e)) {
        visit(e.whenTrue)
        visit(e.whenFalse)
      }
    }
    visit(expression)
    return targets
  }
}

function state(graph) {
  const { ctx, files, owners, calls, resolve, localDecl, edge } = graph
  const slots = new Set(), access = new Map(), bound = new Map()
  const readers = new Set(), writers = new Set()
  let unresolved = 0
  const api = imports(files, ctx?.checker)
  const names = new Map()
  for (const call of calls) {
    const name = api(call)
    if (name) names.set(call, name)
    if (name !== "jotai.atom" || !ts.isVariableDeclaration(call.parent)) continue
    const slot = call.parent
    slots.add(slot)
    for (const [i, f] of call.arguments.entries()) {
      if (!fn(f)) continue
      if (i <= 1 && f.parameters[0]) access.set(f.parameters[0], "get")
      if (i === 1 && f.parameters[1]) access.set(f.parameters[1], "set")
      edge(slot, f, i === 0 ? "DERIVED_BY" : "DISPATCH")
    }
  }

  function slotOf(value, seen = new Set()) {
    const v = expr(value)
    if (!v || seen.size > 10) return
    const d = localDecl(ts.isPropertyAccessExpression(v) ? v.name : v)
    if (!d || seen.has(d)) return
    if (slots.has(d)) return d
    seen.add(d)
    if (ts.isVariableDeclaration(d)) return slotOf(d.initializer, seen)
  }
  function read(slot, call) {
    if (!slot) return unresolved++
    edge(slot, call, "OBSERVED_AT")
    edge(call, owners.get(call), "READ_IN")
    readers.add(call)
  }
  function write(slot, call) {
    if (!slot) return unresolved++
    edge(call, slot, "WRITES")
    writers.add(call)
  }
  function bind(setter, slot) {
    bound.set(setter, slot)
    edge(setter, slot, "SETTER")
  }
  for (const call of calls) {
    if (!ts.isCallExpression(call)) continue
    const name = names.get(call), d = call.parent
    if (
      ["jotai.useAtom", "react.useState", "react.useReducer"].includes(name) &&
      ts.isVariableDeclaration(d) && ts.isArrayBindingPattern(d.name)
    ) {
      const slot = name === "jotai.useAtom" ? slotOf(call.arguments[0]) : d
      if (slot) slots.add(slot)
      const [value, set] = d.name.elements
      if (value && ts.isBindingElement(value)) read(slot, call)
      if (set && ts.isBindingElement(set) && slot) bind(set, slot)
    } else if (name === "jotai.useAtomValue") read(slotOf(call.arguments[0]), call)
    else if (name === "jotai.useSetAtom") {
      const slot = slotOf(call.arguments[0])
      if (slot) bind(call, slot)
      else unresolved++
    } else if (!name && ts.isIdentifier(call.expression)) {
      const mode = access.get(localDecl(call.expression))
      if (mode === "get") read(slotOf(call.arguments[0]), call)
      if (mode === "set") write(slotOf(call.arguments[0]), call)
    }
  }

  // Only an explicit dependency array links a read to an effect.
  const valuesRead = new Map()
  for (const call of readers) {
    if (!ts.isVariableDeclaration(call.parent)) continue
    const binding = call.parent.name
    const value = ts.isArrayBindingPattern(binding) ? binding.elements[0] : call.parent
    if (value) valuesRead.set(value, call)
  }
  const setter = setters(graph, bound)
  for (const call of calls) {
    if (["react.useEffect", "react.useLayoutEffect"].includes(names.get(call))) {
      const [cb, deps] = call.arguments
      if (!cb || !deps || !ts.isArrayLiteralExpression(deps)) continue
      for (const dep of deps.elements) {
        const reader = valuesRead.get(localDecl(dep))
        if (reader) for (const target of resolve(cb)) edge(reader, target, "WATCHES")
      }
    }
    if (ts.isIdentifier(call.expression) || ts.isCallExpression(call.expression)) {
      for (const slot of setter(call.expression)) write(slot, call)
    }
  }

  // Reading a value during an update does not subscribe to later changes.
  for (const call of writers) {
    for (const arg of call.arguments || []) {
      if (!fn(arg)) continue
      walk(arg.body, (n) => {
        if (fn(n)) return false
        if (readers.has(n)) edge(n, call, "DURING_UPDATE")
      })
      edge(call, arg, "TRANSFORM")
    }
  }
  return { slots: slots.size, readers: readers.size, writers: writers.size, unresolved }
}

module.exports = { state }
