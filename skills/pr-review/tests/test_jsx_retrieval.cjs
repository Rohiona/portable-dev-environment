"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const ts = require("typescript")
const { context } = require("../scripts/engine/impact/context.cjs")
const { createRetrieval } = require("../scripts/engine/impact/retrieval.cjs")

function retrieve(changes, unchanged = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-retrieval-"))
  const files = Object.entries(changes).map(([name, [, repo]]) => ({ path: name, repo, before: [] }))
  const retrieval = createRetrieval()
  const nodes = {}
  try {
    for (const side of ["repo", "before"]) {
      fs.mkdirSync(path.join(root, side))
      const put = (name, text) => fs.writeFileSync(path.join(root, side, name), text)
      for (const [name, text] of Object.entries(unchanged)) put(name, text)
      for (const [name, [text]] of Object.entries(changes))
        put(name, side === "repo" ? text : "const prior = <excluded />")
      const ctx = context({ root, files }, side)
      for (const [key, node] of retrieval.scan(ctx)) {
        assert(ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node))
        assert.equal(key[0], side === "repo" ? "q" : "v")
        assert.equal(ctx.changed.has(ctx.file(node)), side === "repo")
        nodes[key] = ctx.file(node)
      }
    }
    const data = retrieval.finish()
    assert.deepEqual(JSON.parse(JSON.stringify(data)), data)
    assert.deepEqual(Object.keys(nodes).sort(), Object.keys(data.sites).sort())
    const retained = new Set([...Object.keys(data.totals), ...data.rows.map((r) => r.c)])
    assert.deepEqual(Object.keys(nodes).sort(), [...retained].sort())
    for (const [key, site] of Object.entries(data.sites)) assert.equal(site.path, nodes[key])
    return data
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
}

const header = 'import { Panel as Box, apply } from "./shared"\n'
const original = "<Box onPick={x => apply(x)} />"
const calls = retrieve({
  "a.tsx": [header + "const a = [" + original + ", <Box/>]\nconst unrelated = <Box/>", [2]],
  "b.tsx": [header + "const b = " + original, [2]],
}, {
  "old.tsx": header + "const old = [<Other onPick={v => apply(v)} />, <Box/>, <Box onPick={apply}/>]",
  "shared.ts": "export function Panel() {}\nexport function apply(v: number) { return v }",
})
assert.deepEqual(calls.totals.q0, { link: 4, change: 1, shape: 3 })
assert.equal(calls.coverage.querySites, 3)
assert.equal(calls.coverage.pairs, 9)
const links = calls.rows.filter((r) => r.q === "q0" && r.channel === "link")
const change = calls.rows.filter((r) => r.q === "q0" && r.channel === "change")
assert.deepEqual(change.map((r) => r.c), ["q2"])
assert.equal(links[0].c, "q2")
assert(links[0].owner && links[0].primary && links[0].callbacks && !links[0].html)
assert.deepEqual(links[0].functions, ["shared.ts#apply"])
assert.deepEqual(links[0].props, ["onPick"])
assert.equal(change[0].score, links[0].score)
assert.equal(change[0].score, 1)
const passed = links.find((r) => r.c === "v2")
assert(passed.callbacks)
assert.deepEqual(passed.functions, ["shared.ts#apply"])
// A shared function alone can score higher than a shared component. Only
// the link channel promotes shared components before sorting by score.
assert.equal(links.at(-1).c, "v0")
assert(!links.at(-1).primary)
assert(links.at(-1).score > links.at(-2).score)
assert.equal(calls.rows.find((r) => r.q === "q0" && r.channel === "shape").c, "v0")

// The first group starts below the cutoff after two late, identical hits.
// Old sites precede the changed site in link ties. The latter still appears
// via change, and the full tied range is visible, even when it exceeds five.
const ties = retrieve({
  "a.tsx": ["const a = <div title='a'/>", [1]],
  "b.tsx": ["const b = <div title='b'/>", [1]],
}, {
  "old.jsx": "const old = [" + "<div/>,".repeat(100) + "<div title='c'/>, <div title='d'/>]",
})
assert.deepEqual(ties.totals.q0, { link: 103, change: 1, shape: 102 })
const hits = ties.rows.filter((r) => r.q === "q0" && r.channel === "link")
assert.deepEqual(hits.map((r) => r.c), ["v100", "v101", "q1", "v0", "v1"])
assert.deepEqual(hits.map((r) => [r.tieStart, r.tieEnd]), [[1, 3], [1, 3], [1, 3], [4, 103], [4, 103]])
assert(hits.every((r) => r.thin === "static" && r.html && r.primary))
assert.equal(ties.sites.v3, undefined)
assert.equal(ties.rows.find((r) => r.q === "q0" && r.channel === "shape" && r.rank === 5).tieEnd, 102)

const wide = "const values = [" + "1,".repeat(500) + "]\n"
const nested = retrieve({
  "nested.tsx": [wide + "const a = <section>\n  <input {...values}/>\n</section>", [3]],
}, { "stable.tsx": wide + "const b = <input {...values}/>" })
assert.equal(nested.coverage.truncatedQueries, 1)
assert.equal(nested.coverage.truncatedCandidates, 1)
assert.equal(nested.sites.q0.openEndLine, 2)
assert.equal(nested.sites.q0.endLine, 4)
assert(!nested.sites.q0.truncated)
assert.equal(nested.sites.q1.expansions, 1)
assert(nested.sites.q1.truncated)
assert(nested.rows.every((r) => r.thin === "noAnchor" && !r.props.length))
assert.deepEqual(nested.totals.q1, { shape: 1, change: 0, link: 1 })

// Structural similarity can be high even without a project link. Standard
// APIs and shared dynamic properties explain the score but do not create one.
const common = retrieve({
  "a.tsx": ["const a = <Item count={Math.max(x, 1)}/>", [1]],
}, { "b.tsx": "const b = <Item count={Math.max(y, 2)}/>" })
assert.deepEqual(common.totals.q0, { link: 0, change: 0, shape: 1 })
assert.deepEqual(common.rows[0].functions, [])
assert.deepEqual(common.rows[0].props, ["count"])
assert.equal(common.rows[0].score, 0.9101) // All but callbacks active: 0.82 / (0.45 + 0.55 * 0.82).

const empty = retrieve({ "a.tsx": ["const a = <div/>\nconst b = 1", [2]] }, { "b.tsx": "const c = <div/>" })
assert.deepEqual(empty.sites, {})
assert.deepEqual(empty.rows, [])
assert.deepEqual(empty.totals, {})
const only = retrieve({ "a.tsx": ["const a = <div/>", [1]] })
assert.deepEqual(only.totals, { q0: { link: 0, change: 0, shape: 0 } })
assert.deepEqual(only.rows, [])
console.log("OK")
