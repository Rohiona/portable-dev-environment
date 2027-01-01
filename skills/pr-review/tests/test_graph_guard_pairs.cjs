"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { scan } = require("../scripts/engine/impact/guard-pairs.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-guards-"))
const changes = []
function put(file, text, changed = false) {
  const dest = path.join(root, "repo", file)
  fs.mkdirSync(path.dirname(dest), { recursive: true })
  fs.writeFileSync(dest, text)
  if (changed) changes.push({ path: file, repo: text.split("\n").map((_, i) => i + 1) })
}
const strict = "typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= 12"
function sample(name, guard, options = {}) {
  const { prefix = "", target = "units", test = false, touched = true, altered = false, client = "" } = options
  put(name + (test ? ".test.ts" : ".ts"), `import { valid as check } from "./validation"
export function send(units:unknown) {
  if (!check(units)) return
  return fetch("/api/${name}", {method:"post", body:JSON.stringify({units})})
}${client}`)
  put("app/api/" + name + "/route.ts", `${prefix}
const allowed = (n:unknown) => ${guard || "true"}
function stored(n:unknown) { return ${strict} }
function write(x:unknown) {
  if (!stored(x)) return null
  return ${altered ? "String(x)" : "x"}
}
export async function POST(request: Request) {
  const payload = await request.json()
  ${guard ? "if (!allowed(payload.units)) return null" : ""}
  return write(payload.${target})
}`, touched)
}
try {
  put("validation.ts", `export function valid(n:unknown) { return ${strict} }`)
  sample("loose", "n === null || Number.isFinite(n)")
  sample("strict", strict)
  sample("boundary", strict + " && n < 12")
  sample("unknown", "remote(n)")
  sample("absent", null)
  sample("shadow", "Number.isFinite(n)", { prefix: "const Number = { isFinite: () => true }" })
  sample("renamed", strict, { target: "other" })
  sample("transformed", strict, { altered: true })
  sample("ignored", strict, { test: true })
  sample("client", strict, { client: "\nconst fetch = () => null" })
  sample("json", strict, { client: "\nconst JSON = { stringify: () => null }" })
  sample("request", strict, { prefix: "type Request = { json(): any }" })
  sample("duplicate", strict)
  put("src/app/api/duplicate/route.ts", "export function POST() {}")
  sample("unrelated", "Number.isFinite(n)", { touched: false })
  put("other.ts", 'export function load() { return fetch("/external", {method:"POST"}) }', true)
  const data = scan(context({ root, files: changes }, "repo"))
  assert.deepEqual(JSON.parse(JSON.stringify(data)), data)
  const rows = Object.fromEntries(data.items.map((item) => [item.pair.split("/").at(-1), item]))
  assert.deepEqual(Object.keys(rows).sort(), ["absent", "boundary", "loose", "shadow", "strict", "unknown"])
  assert.deepEqual(data.gaps, [])
  const observed = (key, input) => rows[key].tests.find((r) => r.input === input).allowed
  assert.deepEqual(observed("loose", 0.5), [false, true, false])
  assert.deepEqual(observed("loose", null), [false, true, false])
  assert.deepEqual(observed("boundary", 12), [true, false, true])
  assert.equal(rows.boundary.status, "条件差あり")
  assert.equal(rows.strict.status, "調べた値で差なし")
  assert.equal(rows.strict.from, "strict.ts:4")
  assert.equal(rows.strict.to, "app/api/strict/route.ts:8")
  assert.equal(rows.strict.stages[0].guards[0].definition, "validation.ts:1")
  for (const name of ["unknown", "absent", "shadow"]) {
    assert.equal(rows[name].status, "未確認")
    assert.equal(rows[name].incomplete, true)
    assert.deepEqual(observed(name, 1), [true, null, name === "shadow" ? null : true])
  }
  assert.deepEqual(scan(context({ root, files: [{ path: "other.ts", repo: [1] }] }, "repo")), { items: [], gaps: [] })
  const changedGuard = scan(context({ root, files: [{ path: "validation.ts", repo: [1] }] }, "repo"))
  assert.ok(changedGuard.items.some((r) => r.pair === "POST /api/unrelated"))
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
