"use strict"

// Exact syntax is a lead for review. No project configuration, module resolution
// or code execution is needed to compare the two saved source trees.
const fs = require("node:fs")
const path = require("node:path")
const crypto = require("node:crypto")
const ts = require("typescript")

const source = file => /\.(?:[cm]?[jt]s|[jt]sx)$/i.test(file) &&
  !/(^|\/)(?:node_modules|\.git|\.aws|\.ssh|\.kube|\.codex|\.claude)(\/|$)|\.env\.|(^|\/)\.env/i.test(file)
const test = /(^|\/)(__tests__|tests?|specs?|__mocks__|__fixtures__|stories)\/|\.(tests?|spec|stories|mock)\./i

function kindOf(n) {
  if (ts.isTypeNode(n)) return "type"
  if (ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n) || ts.isJsxFragment(n)) return "jsx"
  if (ts.isBlock(n)) return ts.isFunctionLike(n.parent) ? "function body" : "block"
  if (ts.isFunctionLike(n) && n.body) return "function"
  if (ts.isObjectLiteralExpression(n) || ts.isArrayLiteralExpression(n)) return "data"
  if (ts.isStatement(n) && !ts.isDeclarationStatement(n) && !ts.isVariableStatement(n) &&
      !ts.isImportDeclaration(n) && !ts.isExportDeclaration(n)) return "statement"
  if (ts.isExpression(n)) return "expression"
}

function definition(n) {
  const p = n.parent
  return (ts.isTypeAliasDeclaration(p) && p.type === n) ||
    (ts.isVariableDeclaration(p) && p.initializer === n) || (ts.isFunctionLike(p) && p.body === n)
}

// Check each path component before descending. A final regular file alone
// does not rule out a symlink in a parent directory.
function read(root, file, limit) {
  const parts = file.split("/")
  if (/[\\:\x00-\x1f]/.test(file) || parts.some(p => !p || p === "." || p === ".."))
    throw new Error("invalid snapshot path")
  let full = root
  for (const part of parts.slice(0, -1)) {
    full = path.join(full, part)
    if (!fs.lstatSync(full).isDirectory()) throw new Error("invalid snapshot directory")
  }
  full = path.join(full, parts.at(-1))
  const stat = fs.lstatSync(full)
  if (!stat.isFile() || stat.size > limit) throw new Error("invalid snapshot file")
  return fs.readFileSync(full)
}

function blob(root, side, file, hash) {
  if (typeof hash !== "string") throw new Error("invalid snapshot hash")
  const data = read(root, side + "/" + file, 2 * 1024 * 1024)
  const id = crypto.createHash(hash.length === 64 ? "sha256" : "sha1")
    .update("blob " + data.length + "\0").update(data).digest("hex")
  if (id !== hash) throw new Error("snapshot blob mismatch")
  return data
}

function changedLines(changes, trees) {
  if (!Array.isArray(changes)) throw new Error("invalid changes")
  const result = new Map()
  for (const { file, ranges } of changes) {
    if (typeof file !== "string" || result.has(file) || !Array.isArray(ranges))
      throw new Error("invalid changed file")
    const ends = { before: 0, repo: 0 }
    for (const { side, start, end } of ranges) {
      if ((side !== "repo" && side !== "before") || !Object.hasOwn(trees[side], file) ||
          !Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start <= ends[side] || end < start)
        throw new Error("invalid changed range")
      ends[side] = end
    }
    result.set(file, ranges.filter(r => r.side === "repo"))
  }
  return result
}

function overlaps(ranges, line, last) {
  let lo = 0, hi = ranges.length
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if (ranges[mid].end < line) lo = mid + 1
    else hi = mid
  }
  return lo < ranges.length && ranges[lo].start <= last
}

function snippets(sf) {
  const cache = new Map(), starts = sf.getLineStarts()
  return line => {
    if (!cache.has(line)) {
      const raw = sf.text.slice(starts[line - 1], starts[line]).trim()
      // At most 120 Unicode characters, including the ellipsis.
      const chars = [...raw.slice(0, 242)]
      cache.set(line, chars.length > 120 ? chars.slice(0, 119).join("") + "…" : raw)
    }
    return cache.get(line)
  }
}

// Intern only syntax from changed sources. A missing child rules out a match
// for its parent, but every sibling still needs a visit for its own matches.
function walk(sf, ids, seed, collect) {
  function visit(node) {
    const parts = [node.kind], token = ts.isToken(node)
    let weight = 0
    if (token) {
      const text = ts.isStringLiteral(node) || ts.isNumericLiteral(node) ? node.text : node.getText(sf)
      parts.push(text)
      weight = /^[\[\](){}:,.;<>]$/.test(text) ? 0 : 1
    } else {
      let complete = true
      for (const child of node.getChildren(sf)) {
        const match = visit(child)
        if (!match) complete = false
        if (complete) {
          parts.push(match.id)
          weight += match.weight
        }
      }
      if (!complete) return
    }
    const key = JSON.stringify(parts)
    let id = ids.get(key)
    if (!id) {
      if (!seed) return
      if (ids.size >= 1000000) throw new Error("syntax index limit")
      id = ids.size + 1
      ids.set(key, id)
    }
    if (!token && weight >= 5) collect(node, id, weight)
    return { id, weight }
  }
  visit(sf)
}

// Intersect enclosing groups across all occurrences. AST spans nest or are
// disjoint. Stable sorting puts the preferred group first for equal spans.
function outerGroups(candidates) {
  const files = new Map()
  for (const group of candidates) {
    for (const { file, start, end } of group.sites) {
      if (!files.has(file)) files.set(file, [])
      files.get(file).push({ group, start, end })
    }
  }
  for (const spans of files.values()) {
    const stack = [], active = new Set()
    for (const span of spans.sort((a, b) => a.start - b.start || b.end - a.end)) {
      while (stack.length && stack.at(-1).end <= span.start) active.delete(stack.pop().group)
      const g = span.group
      g.parents = g.parents ? g.parents.filter(p => active.has(p)) : [...active]
      stack.push(span)
      active.add(g)
    }
  }
  const kept = new Set()
  for (const g of candidates) {
    if (!g.parents.some(p => kept.has(p))) kept.add(g)
  }
  return [...kept]
}

function compare(root, changes) {
  if (!path.isAbsolute(root) || !fs.lstatSync(root).isDirectory()) throw new Error("invalid input root")
  const trees = JSON.parse(read(root, "tree-id.json", 32 * 1024 * 1024))
  for (const side of ["before", "repo"]) {
    if (!trees[side] || typeof trees[side] !== "object" || Array.isArray(trees[side]))
      throw new Error("invalid snapshot index")
  }
  const files = changedLines(changes, trees), ids = new Map(), groups = new Map()
  const counts = { before: 0, repo: 0, reused: 0 }, errors = []
  let sites = 0
  function scan(file, side, seed = false, reuse = false) {
    const data = blob(root, side, file, trees[side][file])
    const sf = ts.createSourceFile(file, data.toString("utf8"), ts.ScriptTarget.Latest, true)
    if (sf.parseDiagnostics.length) {
      if (!seed) errors.push({ file, side })
      return
    }
    if (!seed && !groups.size) return
    const ranges = files.get(file) || [], snippet = snippets(sf), domain = test.test(file) ? "test" : "main"
    walk(sf, ids, seed, (node, id, weight) => {
      const group = groups.get(id)
      if (seed ? group : !group) return
      if (side === "before") {
        group.prior++
        return
      }
      const start = node.getStart(sf), end = node.end
      const pos = sf.getLineAndCharacterOfPosition(start), line = pos.line + 1
      const last = sf.getLineAndCharacterOfPosition(end - 1).line + 1
      const touched = overlaps(ranges, line, last)
      if (seed) {
        if (!touched) return
        const kind = kindOf(node)
        if (!kind) return
        const example = node.getText(sf).replace(/\s+/g, " ").slice(0, 156).replace(/[\ud800-\udbff]$/, "")
        groups.set(id, { kind, weight, example, prior: 0, sites: [] })
        return
      }
      if (++sites > 500000) throw new Error("syntax matches limit")
      group.sites.push({ file, line, last, column: pos.character + 1, touched, def: definition(node),
        domain, snippet: snippet(line), start, end })
      if (reuse) group.prior++
    })
  }

  // Seed first so even earlier occurrences in the same changed file count.
  for (const [file, ranges] of files) {
    if (ranges.length && source(file)) scan(file, "repo", true)
  }
  for (const file of Object.keys(trees.repo).filter(source).sort()) {
    counts.repo++
    scan(file, "repo", false, trees.repo[file] === trees.before[file])
  }
  for (const file of Object.keys(trees.before).filter(source).sort()) {
    counts.before++
    if (trees.repo[file] === trees.before[file]) {
      blob(root, "before", file, trees.before[file])
      counts.reused++
    } else scan(file, "before")
  }
  const increased = [...groups.values()].filter(g => g.sites.length > 1 && g.sites.length > g.prior &&
    g.sites.some(s => s.touched))
  increased.sort((a, b) => b.weight - a.weight || a.example.localeCompare(b.example, "en"))
  const table = outerGroups(increased).map(({ kind, weight, example, prior, sites }, index) => ({
    id: index + 1, kind, weight, example, prior,
    class: sites.every(s => s.domain === sites[0].domain) ? sites[0].domain : "mixed",
    sites: sites.map(({ start, end, ...site }) => site),
  }))
  return { counts, errors, table }
}

module.exports = compare
if (require.main === module) {
  const changes = JSON.parse(fs.readFileSync(0, "utf8"))
  process.stdout.write(JSON.stringify(compare(process.argv[2], changes)))
}
