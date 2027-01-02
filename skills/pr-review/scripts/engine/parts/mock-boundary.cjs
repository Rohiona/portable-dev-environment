"use strict"

// Inspect only the frozen source and the precise test text used by the runner.
// Never load or run modules named in the supplied code.
const path = require("node:path").posix
const ts = require("typescript")
const { extract, bind } = require("./mock-extract.cjs")
const code = /\.[cm]?[jt]sx?$/
const outer = ts.skipOuterExpressions
const key = file => file.replace(code, "").replace(/\/index$/, "")
const fixture = file => /(?:^|\/)(?:__mocks__|__tests__)(?:\/|$)|\.(?:mock|spec|test)\.[cm]?[jt]sx?$/.test(file)
const scope = (file, from, aliases) => {
  if (Object.hasOwn(aliases, file)) return key(aliases[file])
  return file.startsWith(".") ? key(path.join(path.dirname(from), file)) : file
}

// Record uses of bindings, including a receiver populated by a later assignment.
// Follow every possible constructor, even when a subsequent cleanup assigns null.
function usages(text, file, aliases) {
  const sf = ts.createSourceFile("/" + file, text, ts.ScriptTarget.Latest, true)
  if (sf.parseDiagnostics.length) throw Error("invalid source")
  const { origin, symbol } = bind(sf)
  const values = new Map(), sites = []
  const line = n => sf.getLineAndCharacterOfPosition(n.getStart(sf)).line + 1
  function source(n) {
    const ref = origin(n)
    if (ref?.module) return [ref]
    if (ts.isIdentifier(n)) return values.get(symbol(n)) || []
    if (ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n))
      return source(n.expression).map(x => ({...x, parts: [...x.parts, n.name?.text]}))
    if (ts.isNonNullExpression(n) || ts.isParenthesizedExpression(n)) return source(n.expression)
    return []
  }
  function assign(n) {
    let lhs, rhs
    if (ts.isVariableDeclaration(n)) [lhs, rhs] = [n.name, n.initializer]
    if (ts.isBinaryExpression(n) && n.operatorToken.kind === ts.SyntaxKind.EqualsToken)
      [lhs, rhs] = [n.left, n.right]
    if (lhs && ts.isIdentifier(lhs) && rhs && symbol(lhs)) {
      const expr = outer(rhs)
      const refs = source(ts.isNewExpression(expr) || ts.isCallExpression(expr) ? expr.expression : expr)
      if (refs.length) {
        const s = symbol(lhs)
        const refsByModule = new Map([...(values.get(s) || []), ...refs].map(x => [x.module, x]))
        values.set(s, [...refsByModule.values()])
      }
    }
    ts.forEachChild(n, assign)
  }
  function scan(n) {
    if (ts.isTypeNode(n) || ts.isImportDeclaration(n)) return
    const call = ts.isCallExpression(n) || ts.isNewExpression(n)
    const tag = ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)
    const ref = ts.isIdentifier(n) && !ts.isDeclarationName(n) && !ts.isPropertyAccessExpression(n.parent)
    const field = ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n)
    if (call || tag || ref || field) {
      const used = call ? n.expression : tag ? n.tagName : n
      const direct = !call && !tag && (ts.isCallExpression(n.parent) ||
        ts.isNewExpression(n.parent) || ts.isPropertyAccessExpression(n.parent) ||
        ts.isElementAccessExpression(n.parent)) && n.parent.expression === n
      const refs = !direct && source(used)
      if (refs) for (const r of refs) {
        sites.push({file, line: line(n), module: scope(r.module, file, aliases),
          member: r.parts.filter(Boolean).join(".").slice(0, 160), operation: ts.isNewExpression(n) ? "new" :
            call ? ts.isExpressionStatement(n.parent) ? "invoke" : "result" : tag ? "jsx" : "read"})
      }
    }
    ts.forEachChild(n, scan)
  }
  assign(sf)
  scan(sf)
  return sites
}

function inspect({files, target, test, text, aliases = {}, mocks = [], ranges, links = []}) {
  const gaps = [], changes = [], hazards = []
  if (test) {
    // Include mocks installed indirectly by test helpers and by the pre-existing suite.
    for (const [origin, source] of [[test, text], ...Object.entries(files)]) {
      if (!code.test(origin)) continue
      const detected = extract(source, origin)
      for (const m of detected.mocks) {
        // Ordinary product assignments such as window.location = ... are not test setup.
        if (origin !== test && !fixture(origin) && m.module === "@global" &&
            ["assign", "defineProperty", "set"].includes(m.kind)) continue
        changes.push({...m, origin})
      }
      gaps.push(...detected.gaps)
    }
    for (const [name, file] of Object.entries(aliases)) {
      if (fixture(file)) gaps.push("テスト用ファイルへの別名指定を確認してください。")
      if (links.some(l => l.to !== file && l.from === target && l.to !== target &&
          key(l.to).endsWith("/" + name))) gaps.push("別名の参照先が元の実装と一致しません。")
    }
  } else {
    for (const m of mocks) changes.push({...m, origin: target})
  }
  if (Object.keys(files).some(fixture)) gaps.push("テスト用ファイルを検証する実装に含めています。")
  if (changes.length > 256) throw Error("too many replacements")
  if (!changes.length) return {count:0, hazards, gaps}
  const sites = Object.entries(files).filter(([file]) => code.test(file))
    .flatMap(([file, source]) => usages(source, file, aliases))
  function relevant(site) {
    return !ranges || !Object.hasOwn(ranges, site.file) ||
      ranges[site.file].some(([start, stop]) => start <= site.line && site.line <= stop)
  }
  for (const m of changes) {
    const name = scope(m.module, m.origin, aliases)
    const hits = sites.filter(s => s.module === name)
    const local = hits.filter(relevant)
    const block = (reason, affected = local) => hazards.push({
      module:m.module.slice(0, 240), origin:m.origin, kind:m.kind, line:m.line, reason,
      uses:affected.slice(0, 8).map(({file,line,member,operation}) => ({file,line,member,operation}))
    })
    if (m.kind === "spyOn" && m.passthrough) continue // no replacement
    if (name === key(target)) block("target")
    else if (m.derived) block("state")
    else if (m.module === "@global") {
      // Host inputs, never the state being asserted. Do not trust arbitrary globals.
      if (!/^(?:(?:window|globalThis|global|self)\.)?(?:navigator\.|document\.|fetch$|localStorage\.|sessionStorage\.|location\.|Date\.now$|Math\.random$)/.test(m.member || "") ||
          m.behavior === "logic") block("unknown")
    } else if (m.behavior === "environment" || m.behavior === "counter") continue
    else if (local.some(s => s.operation === "new")) block("instance")
    else if (m.behavior === "observer" && hits.length && local.every(s => s.operation === "invoke")) continue
    else if (m.behavior === "inert" && !local.length) continue
    else if (m.passthrough && local.some(s => s.operation === "result")) block("return")
    else if (!hits.length) block("unknown")
    else if (local.length) block("dependency")
    else if (m.behavior === "logic") block("unknown", hits)
  }
  return {count:changes.length, hazards, gaps}
}

module.exports = {inspect, usages}
if (require.main === module) {
  const input = JSON.parse(require("node:fs").readFileSync(0,"utf8"))
  process.stdout.write(JSON.stringify(inspect(input)))
}
