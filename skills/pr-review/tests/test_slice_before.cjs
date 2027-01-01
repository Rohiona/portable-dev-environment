"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const ts = require("typescript")
const { createBefore } = require("../scripts/engine/parts/slice-before.cjs")

const temp = fs.mkdtempSync(path.join(os.tmpdir(), "slice-before-"))
const root = path.join(temp, "before")
function put(file, rows) {
  const name = path.join(root, file)
  fs.mkdirSync(path.dirname(name), { recursive: true })
  fs.writeFileSync(name, rows.join("\n"))
}
function call(file, text = "export function run() { return seed() }") {
  const sf = ts.createSourceFile(file, text, ts.ScriptTarget.ESNext, true)
  let found
  function visit(n) {
    if (ts.isCallExpression(n) && n.expression.text === "seed") found = n
    ts.forEachChild(n, visit)
  }
  visit(sf)
  assert.ok(found)
  return found
}
function unknown(result) {
  assert.deepEqual(Object.keys(result), ["gaps"])
  assert.ok(result.gaps[0])
}

try {
  const file = "src/screen.tsx"
  put(file, [
    "const unrelated = doNotInclude()",
    "export function run(item) {",
    "  const data = read(item)",
    "  if (!data) return null",
    "  switch (data.kind) {",
    "    case 0: throw fail()",
    "    default: return data.ready ?",
    "      <span>{view.render(data)}</span> :",
    "      fallback()",
    "  }",
    "}",
    "function other() { return outside() }",
  ])
  const use = call(file, "export const run = (x) => seed(x)")
  assert.equal(createBefore(undefined)(use, file), undefined)
  const old = createBefore(root)
  const detail = old(use, file)
  assert.deepEqual(detail, {
    scope: "before/src/screen.tsx:2-11",
    checks: [4, 5, 7],
    calls: [
      { line: 3, name: "read" },
      { line: 6, name: "fail" },
      { line: 8, name: "render" },
      { line: 9, name: "fallback" },
    ],
    exits: [4, 6, 7],
    gaps: [],
  })
  assert.equal(old(call(file), file), detail)
  assert.equal(old(call("/after/" + file), file), detail)
  unknown(old(call("other.tsx"), file))
  unknown(old(call(file, "function renamed() { seed() }"), file))
  unknown(old(call(file, "function run() {} function run() { seed() }"), file))
  unknown(old(call(file, "const run = () => schedule(() => seed())"), file))
  unknown(old(call(file, "export default function () { seed() }"), file))
  unknown(old(call(file, "let run = seed()"), file))
  unknown(old(call(file, "seed()"), file))

  // Prepare additional files before opening a fresh snapshot index.
  put("arrow.mts", ["export const run =", "  (x) =>", "    x && step(x)"])
  put("constant.ts", ["const left = omitted(),", "      run = use() ?? spare()"])
  put("nested.ts", [
    "export function run(xs) {",
    "  function hidden() { if (skip()) return nested() }",
    "  const f = () => inside()",
    "  return xs.map(f)",
    "}",
  ])
  put("ambiguous.ts", ["function run() {}", "function run() {}"])
  put("declare.ts", ["declare function run(): void"])
  put("malformed.ts", ["function run( {"])
  put("many.ts", ["function run() {", ...Array(20).fill("  if (check()) return"), "}"])
  const read = createBefore(root)
  assert.deepEqual(read(call("arrow.mts"), "arrow.mts"), {
    scope: "before/arrow.mts:1-3",
    checks: [3],
    calls: [{ line: 3, name: "step" }],
    exits: [3],
    gaps: [],
  })
  assert.deepEqual(read(call("constant.ts", "const run = seed()"), "constant.ts"), {
    scope: "before/constant.ts:2-2",
    checks: [2],
    calls: [
      { line: 2, name: "use" },
      { line: 2, name: "spare" },
    ],
    exits: [],
    gaps: [],
  })
  const nested = read(call("nested.ts"), "nested.ts")
  assert.deepEqual(nested.checks, [])
  assert.deepEqual(nested.calls, [{ line: 4, name: "map" }])
  assert.deepEqual(nested.exits, [4])
  assert.match(nested.gaps.join(), /入れ子/)
  for (const file of ["ambiguous.ts", "declare.ts", "malformed.ts", "missing.ts"])
    unknown(read(call(file), file))
  const many = read(call("many.ts"), "many.ts")
  for (const key of ["calls", "exits", "checks"]) assert.equal(many[key].length, 16)
  assert.match(many.gaps.join(), /上限/)

  // Outside files, symlinks and embedded imports never reach readFileSync.
  const fake = ["export function run() { throw neverRead() }"]
  put("../outside/demo.ts", fake)
  put("node_modules/demo.ts", fake)
  put("demo.d.ts", fake)
  put("demo.js", fake)
  put("safe.ts", [
    'import "../outside/demo"',
    'throw new Error("never execute a snapshot")',
    "export function run() { return pick() }",
  ])
  fs.symlinkSync(path.join(temp, "outside"), path.join(root, "link"))
  fs.symlinkSync(path.join(temp, "outside/demo.ts"), path.join(root, "linked.ts"))
  const checked = createBefore(root)
  const original = fs.readFileSync,
    opened = []
  try {
    fs.readFileSync = (f, ...args) => {
      opened.push(f)
      return original(f, ...args)
    }
    for (const file of [
      "../outside/demo.ts",
      "link/demo.ts",
      "linked.ts",
      "node_modules/demo.ts",
      "demo.js",
      "demo.d.ts",
      "src/../safe.ts",
      path.join(root, "safe.ts"),
    ])
      unknown(checked(call(file), file))
    unknown(createBefore(path.join(root, "link"))(call("demo.ts"), "demo.ts"))
    for (let i = 0; i < 3; i++) assert.equal(checked(call("safe.ts"), "safe.ts").calls[0].name, "pick")
  } finally {
    fs.readFileSync = original
  }
  assert.deepEqual(opened, [path.join(root, "safe.ts")])
} finally {
  fs.rmSync(temp, { recursive: true, force: true })
}
console.log("OK")
