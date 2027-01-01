"use strict"

const assert = require("node:assert/strict")
const crypto = require("node:crypto")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { execFileSync } = require("node:child_process")
const script = require.resolve("../scripts/engine/parts/dry-shapes.cjs")
const compare = require(script)
const root = fs.mkdtempSync(path.join(os.tmpdir(), "syntax-comparison-"))
const index = path.join(root, "tree-id.json")

function snapshots(before, repo, algorithm = "sha1") {
  const trees = { before: {}, repo: {} }
  for (const [side, files] of Object.entries({ before, repo })) {
    for (const [name, body] of Object.entries(files)) {
      const target = path.join(root, side, name)
      fs.mkdirSync(path.dirname(target), { recursive: true })
      fs.writeFileSync(target, body)
      trees[side][name] = crypto.createHash(algorithm)
        .update("blob " + Buffer.byteLength(body) + "\0").update(body).digest("hex")
    }
  }
  fs.writeFileSync(index, JSON.stringify(trees))
  return trees
}

function change(file, start = 1, end = start, side = "repo") {
  return { file, ranges: [{ side, start, end, sampleLine: start, sample: "" }] }
}

try {
  const guard = "qty !== null && qty >= 1"
  const peer = { "lib/stock.mjs": "  const available = qty!==null && /* note */ qty>=1;   " }
  const touched = [change("app/view.tsx", 3)]
  snapshots(peer, { ...peer, "app/view.tsx": "\nif (qty !== null &&\n    qty >= 1) show()" })
  const expected = {
    counts: { before: 1, repo: 2, reused: 1 }, errors: [],
    table: [{
      id: 1, kind: "expression", weight: 7, example: guard, prior: 1, class: "main",
      sites: [
        { file: "app/view.tsx", line: 2, last: 3, column: 5, touched: true, def: false,
          domain: "main", snippet: "if (qty !== null &&" },
        { file: "lib/stock.mjs", line: 1, last: 1, column: 21, touched: false, def: true,
          domain: "main", snippet: peer["lib/stock.mjs"].trim() },
      ],
    }],
  }
  assert.deepEqual(compare(root, touched), expected)
  const cli = execFileSync(process.execPath, [script, root], { input: JSON.stringify(touched) })
  assert.deepEqual(JSON.parse(cli), expected)
  assert.deepEqual(compare(root, [change("app/view.tsx")]).table, [])

  function pair(a, b, file = "new.ts", other = "peer.ts") {
    snapshots({ [other]: b }, { [file]: a, [other]: b })
    return compare(root, [change(file)]).table
  }
  for (const different of ["qty !== null && qty >= 2", "qty !== null && qty > 1", "qty !== null && n >= 1"]) {
    assert.deepEqual(pair("if (" + guard + ") show()", "const x = " + different), [])
  }
  assert.deepEqual(pair("const x = a + b", "const y = a + b"), [])
  assert.equal(pair("const x = a + b + c", "const y = a + b + c")[0].weight, 5)

  const type = "Record<string, Array<number | null>>"
  const types = pair("type Stock = " + type, "interface Product { items: " + type + " }",
    "src/stock.cts", "specs/product.mts")
  assert.deepEqual(types.map(g => [g.kind, g.class, g.sites.map(s => s.def)]), [["type", "mixed", [false, true]]])
  const data = pair("const x = { id: item.key, title: item.name }",
    "const y = {id:item.key,title:item.name}", "app.test.js", "__tests__/util.cjs")
  assert.deepEqual(data.map(g => [g.kind, g.class]), [["data", "test"]])
  const jsx = pair("const a = <Chip label='ok' disabled />", 'const b = <Chip label="ok" disabled />',
    "card.jsx", "other.tsx")
  assert.deepEqual(jsx.map(g => g.kind), ["jsx"])

  // Only collapse a child when one retained parent accounts for every copy.
  const code = "function left() { return " + guard + " }\nfunction right() { return " + guard + " }"
  snapshots({}, { "same.ts": code })
  const edits = [change("same.ts", 2)]
  assert.deepEqual(compare(root, edits).table.map(g => g.kind), ["function body"])
  snapshots({}, { "same.ts": code + "\nconst free = " + guard })
  const nested = compare(root, edits).table
  assert.deepEqual(nested.map(g => [g.id, g.kind, g.sites.length]),
    [[1, "function body", 2], [2, "expression", 3]])
  assert.deepEqual(nested[1].sites.map(s => s.touched), [false, true, false])

  // Moves, existing repetitions and deletions cannot by themselves add copies.
  const value = "const value = " + guard
  snapshots({ ...peer, "old.ts": value }, { ...peer, "moved.ts": value })
  assert.deepEqual(compare(root, [change("old.ts", 1, 1, "before"), change("moved.ts")]).table, [])
  snapshots({ ...peer, "old.ts": value }, { ...peer, "old.ts": value + "; // revised" })
  assert.deepEqual(compare(root, [change("old.ts")]).table, [])
  snapshots({ "old.ts": value }, {})
  assert.deepEqual(compare(root, [change("old.ts", 1, 1, "before")]).table, [])

  // Referencing the new alias in both places should remove the repeated definition.
  const model = "export type Bins = Record<string, Array<number | null>>"
  const panel = "interface Panel {bins: Record<string, Array<number | null>>}"
  snapshots({ "panel.ts": panel }, { "panel.ts": panel, "model.ts": model })
  assert.equal(compare(root, [change("model.ts")]).table.length, 1)
  snapshots({ "panel.ts": panel }, {
    "model.ts": model, "panel.ts": "import type { Bins } from './model'; interface Panel {bins: Bins}",
  })
  assert.deepEqual(compare(root, [change("panel.ts"), change("model.ts")]).table, [])

  const line = "const left = " + guard + ", right = " + guard + " // " + "😀".repeat(140)
  snapshots({}, { "env.ts": line }, "sha256")
  const [same] = compare(root, [change("env.ts")]).table
  assert.deepEqual(same.sites.map(s => s.column), [line.indexOf(guard) + 1, line.lastIndexOf(guard) + 1])
  for (const site of same.sites) assert.equal(site.snippet, [...line].slice(0, 119).join("") + "…")

  const marker = path.join(root, "executed")
  const poison = 'require("node:fs").writeFileSync(' + JSON.stringify(marker) + ', "ran")'
  snapshots({ "a.ts": "let = ;" }, { "b.js": "if (", "run.js": poison, "readme.txt": "if (" })
  assert.deepEqual(compare(root, [change("b.js"), change("run.js")]), {
    counts: { before: 1, repo: 2, reused: 0 },
    errors: [{ file: "b.js", side: "repo" }, { file: "a.ts", side: "before" }], table: [],
  })
  assert(!fs.existsSync(marker))

  const trees = snapshots(peer, peer)
  assert.throws(() => compare(root, [change("lib/stock.mjs", 0)]), /range/)
  fs.writeFileSync(path.join(root, "before/lib/stock.mjs"), "changed")
  assert.throws(() => compare(root, []), /mismatch/)
  const hash = trees.repo["lib/stock.mjs"]
  fs.writeFileSync(index, JSON.stringify({ before: {}, repo: { "../bad.js": hash } }))
  assert.throws(() => compare(root, []), /snapshot path/)
  fs.symlinkSync(path.join(root, "repo/lib"), path.join(root, "repo/linked"), "dir")
  fs.writeFileSync(index, JSON.stringify({ before: {}, repo: { "linked/stock.mjs": hash } }))
  assert.throws(() => compare(root, []), /snapshot directory/)
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
