"use strict"

// All paths refer to in-memory snapshot entries. No loader, compiler plugins,
// test config, filesystem lookups or installed project packages participate.
const ts = require("typescript")
const path = require("node:path").posix
const { configReader } = require("./ast-try/projects.cjs")

function dependencies({ files, configs }, gaps) {
  const read = configReader(new Set(Object.keys(configs).map(f => "/" + f)), f => configs[f.slice(1)])
  const host = {
    fileExists: p => p.startsWith("/") && Object.hasOwn(files, p.slice(1)),
    readFile: () => undefined,
    getCurrentDirectory: () => "/",
  }
  function settings(file) {
    for (let dir = path.dirname("/" + file); ; dir = path.dirname(dir)) {
      for (const name of ["tsconfig.json", "jsconfig.json"]) {
        const key = path.join(dir, name)
        if (Object.hasOwn(configs, key.slice(1))) return read(key)
      }
      if (dir === "/") return {}
    }
  }

  const cache = new Map()
  return function edges(file) {
    if (cache.has(file)) return cache.get(file)
    const children = new Map()
    cache.set(file, children)
    const options = { ...settings(file), allowJs: true, moduleResolution: ts.ModuleResolutionKind.Bundler }
    const ast = ts.createSourceFile(file, files[file], ts.ScriptTarget.Latest)
    if (ast.parseDiagnostics.length) gaps.add("構文を一部解釈できません。")
    function add(node) {
      if (!node || !ts.isStringLiteralLike(node) || node.text.length > 1024) {
        gaps.add("計算で決まる参照や長い参照は追跡できません。")
        return
      }
      const dep = ts.resolveModuleName(node.text, "/" + file, options, host).resolvedModule?.resolvedFileName
      if (dep && host.fileExists(dep)) {
        children.set(dep.slice(1), ast.getLineAndCharacterOfPosition(node.getStart(ast)).line + 1)
      } else if (node.text.startsWith(".")) {
        gaps.add("収録資料だけでは解決できない相対参照があります。")
      }
    }
    function walk(node) {
      if (ts.isImportDeclaration(node)) {
        const c = node.importClause, b = c?.namedBindings
        if (!c?.isTypeOnly && (c?.name || !b || !ts.isNamedImports(b) ||
            !b.elements.length || b.elements.some(e => !e.isTypeOnly))) add(node.moduleSpecifier)
      } else if (ts.isExportDeclaration(node) && node.moduleSpecifier && !node.isTypeOnly) {
        const b = node.exportClause
        if (!b || !ts.isNamedExports(b) || b.elements.some(e => !e.isTypeOnly)) add(node.moduleSpecifier)
      } else if (ts.isImportEqualsDeclaration(node) && !node.isTypeOnly && ts.isExternalModuleReference(node.moduleReference)) {
        add(node.moduleReference.expression)
      } else if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
                 ts.isIdentifier(node.expression) && node.expression.text === "require")) {
        add(node.arguments[0])
      }
      ts.forEachChild(node, walk)
    }
    walk(ast)
    return children
  }
}

function inspect(input) {
  const gaps = new Set(), edges = dependencies(input, gaps), targets = new Set(input.targets)
  const matches = []
  let remaining = 65536
  for (const test of input.tests) {
    const queue = [[test, 0, 0]], seen = new Set([test])
    search: for (const [file, depth, first] of queue) {
      for (const [next, line] of edges(file)) {
        if (--remaining < 0) break search
        if (seen.has(next)) continue
        if (targets.has(next)) {
          matches.push({ test, target: next, depth: depth + 1, line: first || line })
          break search
        }
        seen.add(next)
        if (depth < 2) queue.push([next, depth + 1, first || line])
      }
    }
    if (remaining < 0) {
      gaps.add("参照数の上限を超えたため追跡を打ち切りました。")
      break
    }
  }
  return { matches, gaps: [...gaps] }
}

const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"))
process.stdout.write(JSON.stringify(inspect(input)))
