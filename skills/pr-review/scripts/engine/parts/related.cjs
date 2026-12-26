// Collect direct edges while the TypeScript program is still in memory.
// Resolve symbols, never search by spelling alone. There is no second program.
"use strict"

const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const MAX_LINKS = 4096

function declaration(node) {
  return ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node) ||
    ts.isInterfaceDeclaration(node) || ts.isTypeAliasDeclaration(node) ||
    ts.isEnumDeclaration(node) || ts.isPropertySignature(node) ||
    ts.isMethodDeclaration(node) || ts.isMethodSignature(node) ||
    ts.isPropertyDeclaration(node) ||
    (ts.isVariableDeclaration(node) && ts.isVariableStatement(node.parent.parent) &&
      ts.isSourceFile(node.parent.parent.parent))
}

function statementOf(node) {
  return ts.isVariableDeclaration(node) ? node.parent.parent : node
}

function isReference(id) {
  const p = id.parent
  if (ts.isImportSpecifier(p) || ts.isImportClause(p) || ts.isNamespaceImport(p) ||
      ts.isExportSpecifier(p) || ts.isJsxClosingElement(p)) return false
  if (ts.isShorthandPropertyAssignment(p) || ts.isPropertyAccessExpression(p) ||
      ts.isJsxAttribute(p)) return true
  return p.name !== id
}

// Only look at symbols that are defined in the filtered snapshot. Multiple
// declarations (merging or overloads) are left for the ordinary reader.
function collect(L, diff, sources) {
  const changes = parseChanges(diff)
  const checker = L.prog.getTypeChecker()
  const spans = new Map(), changed = new Map(), names = new Set()
  const links = [], seen = new Set()
  let limited = false
  function span(node) {
    if (!spans.has(node)) {
      const sf = node.getSourceFile()
      const line = (pos) => sf.getLineAndCharacterOfPosition(pos).line + 1
      spans.set(node, { path: L.rel(sf.fileName), start: L.line(node), end: line(node.end) })
    }
    return spans.get(node)
  }
  function resolve(id) {
    let s = ts.isShorthandPropertyAssignment(id.parent)
      ? checker.getShorthandAssignmentValueSymbol(id.parent)
      : checker.getSymbolAtLocation(id)
    if (s?.flags & ts.SymbolFlags.Alias) s = checker.getAliasedSymbol(s)
    const d = s?.declarations?.length === 1 && s.declarations[0]
    return d && declaration(d) && sources.has(L.rel(d.getSourceFile().fileName)) ? d : null
  }
  function add(file, line, kind, path, start, end, anchor) {
    if (line < 1 || start < 1 || end < start || !sources.has(path)) return
    if (file === path && start <= line && line <= end) return
    const key = JSON.stringify([file, line, kind, path, start, end, anchor])
    if (seen.has(key)) return
    if (links.length >= MAX_LINKS) {
      limited = true
      return
    }
    seen.add(key)
    links.push({ file, line, kind, path, start, end, anchor })
  }
  for (const [file, lines] of changes) {
    const src = sources.get(file)
    if (!src || !lines.size) continue
    const ordered = Array.from(lines).sort((a, b) => a - b)
    L.walk(src, (node) => {
      if (declaration(node)) {
        const { start, end } = span(statementOf(node))
        const line = ordered.find((n) => start <= n && n <= end)
        if (line) {
          changed.set(node, { file, line })
          if (node.name && ts.isIdentifier(node.name)) names.add(node.name.text)
        }
      }
      if (!ts.isIdentifier(node) || !isReference(node)) return
      const line = L.line(node)
      if (!lines.has(line)) return
      const d = resolve(node)
      if (!d) return
      const { path, start, end } = span(statementOf(d))
      add(file, line, "definition", path, start, end, start)
    })
  }
  if (changed.size) {
    // Alias bindings and default imports can have a different local name.
    // Build a per-file filter, then require a symbol identity match.
    for (const [file, src] of sources) {
      const aliases = new Set()
      for (const st of src.statements) {
        if (!ts.isImportDeclaration(st) || !st.importClause) continue
        const clause = st.importClause
        if (clause.name) aliases.add(clause.name.text)
        if (clause.namedBindings && ts.isNamedImports(clause.namedBindings)) {
          for (const el of clause.namedBindings.elements) aliases.add(el.name.text)
        }
      }
      const last = src.getLineAndCharacterOfPosition(src.end).line +
        (src.text.endsWith("\n") ? 0 : 1)
      L.walk(src, (id) => {
        if (!ts.isIdentifier(id) || !(names.has(id.text) || aliases.has(id.text)) ||
            !isReference(id)) return
        const d = resolve(id)
        const match = changed.get(d)
        if (!match) return
        const at = L.line(id)
        if (changes.get(file)?.has(at)) {
          // Changes on both sides are already in the patch. The definition
          // edge connects the two packets.
          return
        }
        if (match.file === file && d.pos <= id.pos && d.end >= id.end) return
        add(match.file, match.line, "usage", file, Math.max(1, at - 2), Math.min(last, at + 3), at)
      })
    }
  }
  return { links, limited }
}

module.exports = collect
