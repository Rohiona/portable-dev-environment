"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { execFileSync } = require("node:child_process")
const { scan } = require("../scripts/engine/impact/scan.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-impact-"))
const output = path.join(root, "out")
const sentinel = path.join(root, "executed")
function put(name, text) {
  const filename = path.join(root, name)
  fs.mkdirSync(path.dirname(filename), { recursive: true })
  fs.writeFileSync(filename, text)
}
const read = (name) => JSON.parse(fs.readFileSync(path.join(output, name + ".json"), "utf8"))
try {
  fs.mkdirSync(output)
  put("outside.ts", "export const outside = 99")
  for (const side of ["repo", "before"]) {
    put(
      side + "/tsconfig.json",
      JSON.stringify({
        compilerOptions: {
          paths: { "@parts/*": ["./view/*"] },
          plugins: [{ name: "./plugin.js" }],
        },
      }),
    )
    put(side + "/plugin.js", 'require("node:fs").writeFileSync(' + JSON.stringify(sentinel) + ', "executed")')
    put(side + "/node_modules/vendor/index.ts", "export const vendor = 100")
    fs.symlinkSync(path.join(root, "outside.ts"), path.join(root, side, "linked.ts"))
    put(
      side + "/view/panel.tsx",
      [
        "function record() {}",
        "export function Panel({shown: visible, title}: {shown: boolean, title: string}) {",
        "  if (!visible) return null",
        "  record()",
        "  return <h1>{title}</h1>",
        "}",
      ].join("\n"),
    )
    put(
      side + "/page.tsx",
      [
        'import { Panel } from "@parts/panel"',
        'import { outside } from "./linked"',
        'import { vendor } from "vendor"',
        "export function Page(count: number) {",
        "  const shown = count " + (side === "repo" ? ">=" : ">") + " 3",
        '  return <Panel shown={shown} title="Header" />',
        "}",
        "const decoy = [outside, vendor]",
      ].join("\n"),
    )
  }
  put("repo/added.test.js", "const limit = Math.max(8, 2)\nconst more = Math.max(...values, 3)")
  put("before/deleted.mts", "const previous = 42")
  const files = [
    { path: "page.tsx", repo: [6, 5, 8], before: [5, 6] },
    { path: "added.test.js", repo: [1, 2], before: [] },
    { path: "deleted.mts", repo: [], before: [1] },
  ]
  const spec = { root, files }
  const file = path.join(root, "spec.json")
  fs.writeFileSync(file, JSON.stringify(spec))
  execFileSync(process.execPath, [require.resolve("../scripts/engine/impact/scan.cjs"), file, output])
  assert(!fs.existsSync(sentinel))
  assert.deepEqual(read("files"), files)
  const labels = read("labels")
  assert.deepEqual(labels.B3, { side: "before", file: "deleted.mts" })
  const rows = read("all")
  assert.deepEqual(
    rows.map((r) => r.position),
    rows.map((_, i) => i + 1),
  )
  assert.deepEqual([...new Set(rows.map((r) => r.columns[0].split(":")[0]))], ["N1", "N2", "B1", "B3"])
  assert.equal(rows.find((r) => r.source.name === "8").target.status, "標準型の引数")
  assert.equal(rows.find((r) => r.source.name === "3").target.status, "展開後の位置未確定")
  for (const name of ["vendor", "outside"]) {
    assert.equal(rows.find((r) => r.source.name === name).source.stop, "定義未解決")
  }
  const signatures = []
  for (const side of ["repo", "before"]) {
    const raw = read("raw/" + side)
    const units = read("units-" + side)
    const transfers = rows.filter((r) => r.side === side)
    assert.deepEqual(
      units.flatMap((u) => u.members).sort((a, b) => a - b),
      transfers.map((t) => t.position),
    )
    assert(raw.files.includes("view/panel.tsx"))
    assert(!raw.files.includes("linked.ts"))
    const port = raw.edges.find((e) => e[2] === "JSX属性→引数:shown")
    assert.equal(raw.units[port[0]].focus, true)
    assert.equal(raw.units[port[1]].focus, false)
    const shown = transfers.find((r) => r.target.name === "Panel.shown")
    assert.equal(shown.target.bindingName, "visible")
    assert.equal(shown.source.path[0].at.line, 5)
    assert.deepEqual(labels[shown.locations[0].split(":")[0]], { side, file: "view/panel.tsx" })
    assert.equal(shown.target.uses[0].at.line, 3)
    const { routes } = read(side + "-routes")
    assert.equal(routes.length, 1)
    const [route] = routes
    assert.equal(route.name, "record")
    assert.equal(route.source.file, "page.tsx")
    assert.equal(route.branch, "true")
    assert.equal(route.touched, true)
    assert.deepEqual(
      route.hops.map((h) => h.kind),
      ["const", "jsx", "not", "early return", "call"],
    )
    signatures.push(route.shape)
  }
  assert.notEqual(...signatures)
  assert.throws(() => scan(spec, output), /empty output/)
  assert.throws(() => scan({ root, files: [{ ...files[0], path: "../outside.ts" }] }, output), /changed path/)
  assert.throws(() => scan({ root, files: [{ ...files[0], repo: [0] }] }, output), /positive line/)
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
