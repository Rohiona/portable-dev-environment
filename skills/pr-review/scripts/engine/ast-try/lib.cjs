const ts = require("typescript"),
  path = require("path"),
  createProgram = require("./projects.cjs")
exports.ts = ts
exports.load = (root) => {
  root = path.resolve(root)
  const prog = createProgram(root, (process.env.DIRS || "src").split(","))
  const ck = prog.getTypeChecker(),
    walk = (n, f) => {
      f(n)
      ts.forEachChild(n, (c) => walk(c, f))
    },
    rel = (f) => path.relative(root, f)
  const isTop = (n) =>
    (ts.isFunctionDeclaration(n) ||
      ts.isVariableStatement(n) ||
      ts.isClassDeclaration(n) ||
      ts.isExportAssignment(n) ||
      ts.isExpressionStatement(n)) &&
    ts.isSourceFile(n.parent)
  const top = (d) => {
    for (let n = d; n; n = n.parent) {
      if (isTop(n)) return n
      if (ts.isImportDeclaration(n)) return
    }
  }
  const resolve = (id) => {
    let s = ts.isShorthandPropertyAssignment(id.parent)
      ? ck.getShorthandAssignmentValueSymbol(id.parent)
      : ck.getSymbolAtLocation(id)
    if (!s) return []
    if (s.flags & ts.SymbolFlags.Alias) s = ck.getAliasedSymbol(s)
    return (s.declarations || [])
      .filter((d) => !ts.isSourceFile(d))
      .map(top)
      .filter(Boolean)
  }
  const srcs = prog.getSourceFiles()
  const line = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.getStart()).line + 1
  const nameOf = (n) =>
    ts.isVariableStatement(n)
      ? n.declarationList.declarations.map((d) => d.name.getText()).join(",")
      : n.name?.text || "(式)"
  return { prog, walk, rel, top, isTop, resolve, srcs, line, nameOf, root }
}
