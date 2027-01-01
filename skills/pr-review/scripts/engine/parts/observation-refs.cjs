"use strict"
const { ts } = require("../ast-try/lib.cjs")

// Only shorten the prose. Keep every full location in sites / peers for
// navigation, packet ownership and the reviewer's evidence.
function compactRefs(refs) {
  const files = new Map()
  for (const ref of refs) {
    const i = ref.lastIndexOf(":")
    const file = ref.slice(0, i)
    if (!files.has(file)) files.set(file, new Set())
    files.get(file).add(Number(ref.slice(i + 1)))
  }
  return [...files].map(([file, lines]) =>
    file + ":" + [...lines].sort((a, b) => a - b).join("、L")
  ).join("／")
}

function reactHook(checker, expression) {
  const callee = ts.skipOuterExpressions(expression)
  const direct = ts.isIdentifier(callee)
  const base = direct ? callee : ts.isPropertyAccessExpression(callee) && callee.expression
  if (!base || !ts.isIdentifier(base)) return
  const declarations = checker.getSymbolAtLocation(base)?.declarations
  if (declarations?.length !== 1) return
  const decl = declarations[0]
  if (ts.findAncestor(decl, ts.isImportDeclaration)?.moduleSpecifier.text !== "react") return
  if (direct && ts.isImportSpecifier(decl)) return (decl.propertyName || decl.name).text
  if (!direct && (ts.isImportClause(decl) || ts.isNamespaceImport(decl))) return callee.name.text
}

module.exports = { compactRefs, reactHook }
