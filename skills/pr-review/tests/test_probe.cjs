"use strict"

const assert = require("node:assert/strict")
const path = require("node:path")
const { spawnSync } = require("node:child_process")
const engine = path.resolve(__dirname, "../scripts/engine/probe.cjs")
const entry = "src/main.ts"
let checked = 0

function invoke(input) {
  const p = spawnSync(process.execPath, ["--no-warnings", engine], {
    input: JSON.stringify(input), encoding: "utf8", timeout: 8000,
    env: { PROBE_SYNTHETIC_TEST: "private-example-value" },
  })
  assert.equal(p.status, 0, p.error?.message ?? p.stderr)
  assert.equal(p.stderr, "")
  assert(!p.stdout.includes("private-example-value"))
  checked++
  return JSON.parse(p.stdout)
}

function probe(source, { files, ...options } = {}) {
  return invoke({ files: { [entry]: source, ...files }, entry, symbol: "run", cases: [{ args: [] }], ...options })
}

function reject(source, options) {
  const r = probe(source, options)
  assert.equal(r.ok, false, JSON.stringify(r).slice(0, 100))
  // A failure carries a short code and, at most, a bounded description of what stopped it.
  assert.deepEqual(Object.keys(r).filter((k) => k !== "detail").sort(), ["error", "ok"])
  assert(r.error && r.error.length < 80)
  assert(JSON.stringify(r.detail ?? null).length < 4000)
  return r
}

const observed = probe(`import { get } from "./lib"
import type { Row } from "./types"
import { save } from "example"
let count = 0
export async function run(row: Row) {
  row.count = ++count
  const result = await get(row)
  row.count += 10
  try { save(result) } catch (e) { console.warn(e.message) }
  console.log("processed", row.count)
  console.error("recorded", result)
  return { result, row }
}`, {
  files: {
    "src/lib/index.ts": 'export { get } from "../get.js"',
    "src/get.ts": 'import f from "./request"; export async function get(x: object) { return await f(x) }',
    "src/unused.ts": 'throw Error("private-example-value")',
  },
  mocks: {
    "./request": { default: { return: { id: 7 } } },
    example: { save: { throw: "injected" } },
  },
  cases: [{ args: [{ x: 1 }] }, { args: [{ x: null }] }],
})
assert.equal(observed.ok, true, observed.error)
assert(observed.runtime.includes("quickjs"))
assert.deepEqual(observed.declaration, { from: 5, to: 13 })
assert.deepEqual(observed.results, [1, null].map((x) => ({
  value: { result: { id: 7 }, row: { x, count: 11 } },
  calls: [
    { module: "./request", symbol: "default", args: [{ x, count: 1 }], threw: false },
    { module: "example", symbol: "save", args: [{ id: 7 }], threw: true },
  ],
  logs: [
    { level: "warn", text: "injected" }, { level: "log", text: "processed 11" },
    { level: "error", text: 'recorded {"id":7}' },
  ],
  loaded: [entry, "src/lib/index.ts", "src/get.ts"],
})))

const defaults = probe("export default (a, b) => [a, b]", {
  symbol: "default", cases: [{ args: [null, '"\\\n\0🍀'] }],
})
assert.deepEqual(defaults.results[0].value, [null, '"\\\n\0🍀'])
assert.deepEqual(defaults.declaration, { from: 1, to: 1 })
const reexport = probe('export { run } from "./other"', { files: { "src/other.ts": "export const run=()=>null" } })
assert.equal(reexport.results[0].value, null)
assert.equal(reexport.declaration, null)
const asyncModule = probe(`await 0
export function then(resolve) { resolve({ run: () => "substituted" }) }
export function run() { return "actual" }`)
assert.equal(asyncModule.results[0].value, "actual")
assert.deepEqual(asyncModule.declaration, { from: 3, to: 3 })
const reassigned = probe("export function run() { return 1 }; run = () => 2")
assert.equal(reassigned.results[0].value, 2)
assert.equal(reassigned.declaration, null)

const isolated = probe(`export const run = () => [
  typeof require, typeof process, typeof fetch, typeof XMLHttpRequest, typeof WebSocket, typeof Deno,
  typeof global, typeof Buffer, typeof WebAssembly, typeof eval, typeof Function, typeof setTimeout,
  typeof (() => {}).constructor, typeof (async () => {}).constructor, typeof console.log.constructor
]`)
assert.deepEqual(isolated.results[0].value, Array(15).fill("undefined"))
assert.deepEqual(isolated.declaration, { from: 1, to: 5 })
const stable = probe(`export function run() {
  JSON.stringify = () => "forged"
  Object.prototype.toJSON = () => "forged"
  console.warn("real")
  return { ok: true, calls: ["not an actual call"] }
}`)
assert.deepEqual(stable.results, [{
  value: { ok: true, calls: ["not an actual call"] }, calls: [],
  logs: [{ level: "warn", text: "real" }], loaded: [entry],
}])

const mocks = { "./unit": { get: { return: 7 } } }
reject('import { get } from "./unit"; export function run() { return get() }', {
  mocks, files: { "src/unit/index.ts": "export function get() { return 9 }" },
})
reject('import { absent } from "./unit"; export function run() { try { return absent() } catch { return 2 } }', { mocks })
reject('import * as x from "./unit"; export function run() { return x.absent?.() ?? true }', { mocks })
// Name every import that has neither a source file nor a mock, in one response.
assert.deepEqual(
  reject(`import { readFile } from "node:fs"
import fallback, * as extra from "pkg"
export { again } from "node:fs"
export function run() { return [readFile, fallback, extra] }`).detail,
  { missing: [
    { name: "node:fs", names: ["readFile", "again"], files: [entry], more: 0 },
    { name: "pkg", names: ["default", "*"], files: [entry], more: 0 },
  ] })
assert.deepEqual(
  reject('import { get } from "./unit"; export function run() { return get() }', {
    mocks, files: { "src/unit/index.ts": "export function get() { return 9 }" },
  }).detail, { masked: [{ name: "./unit", names: [], files: [entry], more: 0 }] })
reject('import { x } from "../../outside"; export function run() { return x() }', {
  mocks: { "../../outside": { x: { return: true } } },
})
reject('export function run() { try { import("./unit") } catch {} return 1 }', { mocks })
reject('export function run() { try { require("example") } catch {} return 1 }')
reject('function run() { return true }')
reject('export function run() { throw Error("private-example-value") }')
reject('export async function run() { throw Error("private-example-value") }')
reject('export function run() { return new Promise(() => {}) }')
reject('export function run() { console.log = () => {}; return true }')
reject('export function run() { while (true) {} }')
reject('export async function run() { while (true) await null }')
reject('export function run() { return new ArrayBuffer(64 * 1024 * 1024).byteLength }')
reject('export function run() { return "x".repeat(300000) }')
reject('export function run() { try { for (let i = 0; i < 300; i++) console.log(i) } catch {} return 1 }')
for (const expr of ["undefined", "NaN", "[1, , 2]", "{nested: undefined}", "{get x(){return 1}}", "1n"]) {
  reject("export function run() { return " + expr + " }")
}
console.log("OK", checked, "isolated synthetic probes")
