"use strict"

const assert = require("node:assert/strict")
const { spawnSync } = require("node:child_process")
const { createHash } = require("node:crypto")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { scan } = require("../scripts/engine/whole/scan.cjs")
const { input } = require("../scripts/engine/whole/input.cjs")

const home = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "review-whole-")))
const root = path.join(home, "input")
const stage = path.join(home, "stage")
const marker = path.join(home, "executed")
const tree = { before: {}, repo: {} }
const data = 'data/a, "b".json'
const files = [
  { path: data, before: [2], repo: [3, 2] },
  { path: "readme.md", before: [1], repo: [] },
  { path: "page.tsx", before: [], repo: [7] },
  { path: "bad.ts", before: [], repo: [1] },
]
function put(side, name, text) {
  const file = path.join(root, side, name)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, text)
  const hash = createHash(side === "repo" ? "sha1" : "sha256")
  tree[side][name] = hash.update("blob " + Buffer.byteLength(text) + "\0").update(text).digest("hex")
}
function spec(changes = files) {
  fs.writeFileSync(path.join(stage, "spec.json"), JSON.stringify({ root, files: changes }))
  fs.writeFileSync(path.join(root, "tree-id.json"), JSON.stringify(tree))
}
function run(side) {
  return spawnSync(process.execPath, [require.resolve("../scripts/engine/whole/scan.cjs"), stage, side], {
    encoding: "utf8", env: { ...process.env, NODE_NO_WARNINGS: "1" },
  })
}

function csv(text, header) {
  const [first, ...lines] = text.trimEnd().split("\n")
  assert.equal(first, header)
  const keys = header.split(",")
  return lines.map((line) => {
    const values = [...line.matchAll(/(?:^|,)("(?:[^"]|"")*"|[^,]*)/g)].map(([, s]) =>
      s.startsWith('"') ? s.slice(1, -1).replaceAll('""', '"') : s)
    assert.equal(values.length, keys.length)
    return Object.fromEntries(keys.map((k, i) => [k, values[i]]))
  })
}

function output(side) {
  const read = (suffix) => fs.readFileSync(path.join(stage, side + "-" + suffix), "utf8")
  const stats = JSON.parse(read("stats.json"))
  const aligned = JSON.parse(read("files.json"))
  const nodes = csv(read("nodes.csv"), "id,rev,file,kind,name,lo,hi,start,stop,changed")
  const edges = csv(read("edges.csv"), "src,dst,rel")
  const ids = new Map(nodes.map((node) => [node.id, node]))
  assert.equal(ids.size, nodes.length)
  assert.equal(nodes.length, stats.files + stats.ast)
  assert.equal(new Set(edges.map((e) => JSON.stringify(e))).size, edges.length)
  assert.equal(stats.changedNodes, nodes.filter((n) => n.changed === "true").length)
  const kinds = {}, counts = {}
  for (const node of nodes) {
    assert.equal(node.rev, side)
    assert.equal(Number(node.id) > 1_000_000_000, side === "repo")
    kinds[node.kind] = (kinds[node.kind] || 0) + 1
    if (node.kind === "File") {
      assert.equal(Number(node.id), aligned[node.file])
      assert.equal(node.name, tree[side][node.file])
    }
  }
  for (const { src, dst, rel } of edges) {
    assert.ok(ids.has(src) && ids.has(dst) && src !== dst)
    counts[rel] = (counts[rel] || 0) + 1
  }
  assert.deepEqual(kinds, stats.kinds)
  assert.deepEqual(counts, stats.counts)
  const pairs = (name) => edges.filter((e) => e.rel === name).map((e) => [ids.get(e.src).name, ids.get(e.dst).name])
  return { stats, nodes, pairs, counts }
}

try {
  fs.mkdirSync(stage)
  put("before", data, '{\n "a": "旧"\n}')
  put("before", "readme.md", "const docsOnly = 2")
  put("repo", data, '{\n "a": "新",\n "b": 0\n}')
  put("repo", "bad.ts", "const x = ;")
  put("repo", "bad.json", '{"broken": }')
  put("repo", "plugin.cjs", 'require("node:fs").writeFileSync(' + JSON.stringify(marker) + ', "executed")')
  put("repo", "tsconfig.json", '{"compilerOptions":{"paths":{"@/*":["src/*"]},"plugins":[{"name":"./plugin.cjs"}]}}')
  put("repo", "src/view.tsx", "export function Button() {return <button />}\nexport function record() {}")
  put("repo", "page.tsx", [
    'import {Button, record} from "@/view"',
    'import {atom as create, useAtomValue, useSetAtom} from "jotai"',
    'import React from "react"',
    'const status = create(0), latest = create(get => get(status))',
    'function useWrite() { return useSetAtom(status) }',
    'export function Page() {',
    '  const enabled = useAtomValue(latest)',
    '  const write = useWrite()',
    '  const [open, setOpen] = React.useState(false)',
    '  React.useEffect(() => record(), [enabled])',
    '  const action = () => { write(1); setOpen(true) }',
    '  return open && <Button onClick={action}/>',
    '}',
    'function shadow(useSetAtom) { useSetAtom(status)(0) }',
    'function check(data) {',
    '  if (lookup("field", data).some(({ value }) => value === "kind")) throw Error()',
    '  return {state:"ok"}',
    '}',
    'function active() { return true }',
    'const ready = active()',
    'if (!ready) record(); else record()',
    'queue(record()); adjacent()',
    'switcher()',
    'function switcher() { switch(result.state){ case "ok": break } }',
    'const dispatch = create(null, (get, set) => set(status, n => n + get(latest)))',
  ].join("\n"))
  const long = "a".repeat(2100)
  put("repo", "literals.js", [
    'const a = "a  b", b = "a b", c = "a\u2028b"',
    'const d = "' + long + '1", e = "' + long + '2"',
  ].join("\n"))
  spec()
  const result = run("before")
  assert.equal(result.status, 0, result.stderr)
  assert.equal(result.stdout, "")
  const before = output("before")
  assert.equal(before.stats.parsed, 0)
  assert.equal(before.stats.jsonFiles, 1)
  assert.equal(before.stats.directLines, 2)
  assert.equal(before.nodes.filter((n) => n.file === "readme.md").length, 1)
  assert.equal(before.nodes.find((n) => n.name === '"旧"').changed, "true")

  scan(stage, "repo")
  assert.ok(!fs.existsSync(marker))
  const { nodes, stats, pairs, counts } = output("repo")
  assert.deepEqual(stats.diagnostics, ["bad.json", "bad.ts"])
  assert.equal(stats.directLines, 4)
  assert.equal(stats.parsed, 5)
  assert.equal(stats.jsonFiles, 3)
  assert.equal(stats.files, 8)
  assert.equal(nodes.find((n) => n.name === '"新"').changed, "true")
  assert.equal(nodes.find((n) => n.file === data && n.name === "0").changed, "true")
  assert.deepEqual(pairs("RENDERS"), [["Button", "Button"]])
  assert.deepEqual(pairs("HANDLES"), [["onClick", "action"]])
  assert.deepEqual(pairs("REJECT_TEST"), [["throw Error()", '"kind"']])
  assert.deepEqual(pairs("LOOKUP_FIELD"), [['"kind"', '"field"']])
  assert.deepEqual(pairs("CHECKS_FIELD"), [['"kind"', "value"]])
  assert.deepEqual(pairs("GATE_OFF"), [["record", "active"]])
  assert.deepEqual(pairs("GATE_ON"), [["record", "active"]])
  assert.deepEqual(pairs("CASE_KEY"), [['"ok"', "result.state"]])
  assert.deepEqual(pairs("PRODUCES"), [["check", "state"]])
  assert.deepEqual(pairs("FIELD_VALUE"), [["state", '"ok"']])
  assert.ok(pairs("CALLS").some(([a, b]) => a === "record" && b === "record"))
  assert.deepEqual(pairs("ARG_CALL").filter(([a]) => a === "queue"), [["queue", "record"]])
  assert.ok(counts.RETURNS && counts.IMPORT && counts.REF && counts.NESTED && counts.DERIVED_BY)
  assert.equal(counts.WATCHES, 1)
  assert.deepEqual(stats.states, { slots: 4, readers: 4, writers: 3, unresolved: 0 })
  assert.deepEqual(pairs("WRITES"), [["set", "status"], ["write", "status"], ["setOpen", "[open, setOpen]"]])
  assert.deepEqual(pairs("DURING_UPDATE"), [["get", "set"]])
  assert.equal(counts.DISPATCH, 1)
  assert.equal(counts.TRANSFORM, 1)
  const literals = nodes.filter((n) => n.file === "literals.js" && n.kind === "StringLiteral")
  assert.equal(new Set(literals.map((n) => n.name)).size, 5)
  assert.equal(literals.at(-1).lo, "2")

  // Validate inputs before opening the compiler or touching an output file.
  const check = () => input(stage, "repo")
  spec([...files, files[0]])
  assert.throws(check, /Duplicate/)
  spec([{ ...files[0], path: "../outside.ts" }])
  assert.throws(check, /path/)
  spec([{ ...files[0], repo: [0] }])
  assert.throws(check, /lines/)
  spec([{ ...files[0], repo: [2, 2] }])
  assert.throws(check, /Duplicate/)
  spec([{ ...files[0], repo: [10] }])
  assert.throws(check, /outside/)
  spec()
  assert.throws(() => input(stage, ".."), /revision/)
  assert.throws(() => input("relative", "repo"), /directory/)
  fs.writeFileSync(path.join(root, "repo/page.tsx"), "SENSITIVE_SENTINEL")
  const error = run("repo")
  assert.equal(error.status, 1)
  assert.ok(!error.stdout && !error.stderr.includes(home) && !error.stderr.includes("SENSITIVE_SENTINEL"))
  assert.throws(check, /blob/)
  fs.unlinkSync(path.join(root, "repo/page.tsx"))
  fs.symlinkSync(path.join(root, "repo/plugin.cjs"), path.join(root, "repo/page.tsx"))
  assert.throws(check, /entry/)
  fs.unlinkSync(path.join(root, "repo/page.tsx"))
  assert.throws(check, /Missing/)
  fs.symlinkSync(stage, path.join(root, "repo/extra"))
  assert.throws(check, /entry/)
} finally {
  fs.rmSync(home, { recursive: true, force: true })
}
