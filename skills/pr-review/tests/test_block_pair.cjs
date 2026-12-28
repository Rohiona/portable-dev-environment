"use strict"

const assert = require("node:assert/strict")
const blockPair = require("../scripts/engine/parts/block-pair.cjs")
const compare = require("../scripts/engine/compare-functions.cjs")

const file = "src/size.ts"
const source = `import { read } from "./read"
export function project(data: any, out: any) {
  const first = read(data, "width")
  const width = typeof first === "number" ? first : Number(first)
  if (Number.isFinite(width)) out.width = width
  const second = read(data, "height")
  const height = typeof second === "number" ? second : Number(second)
  if (Number.isFinite(height)) { out.height = height }
  return out
}
throw Error("module setup must not run")`
const base = {
  files: { [file]: source },
  left: { file, name: "project", from: 3, to: 5 },
  right: { file, name: "project", from: 6, to: 8 },
  available: ["src/read.ts"], configs: {},
  cases: [0, "12", "invalid"].map(v => ({ args: [v] })),
}
const direct = source.replace('read(data, "width")', "data.width")
  .replace('read(data, "height")', "data['height']")
const plan = (text, extra = {}) => blockPair({ ...base, files: { [file]: text }, ...extra })

async function test() {
  const copy = JSON.stringify(base)
  const pending = blockPair(base)
  assert.equal(JSON.stringify(base), copy)
  assert.notEqual(pending.left.name, pending.right.name)
  assert(pending.left.from > base.right.to && pending.right.from > pending.left.to)
  assert.deepEqual(await compare(pending), { needed: ["src/read.ts"] })
  const original = { ...base, files: { ...base.files, "src/read.ts":
    "export const read = (d, key) => d[key]" } }
  const same = await compare(blockPair(original))
  assert.deepEqual(same.left, same.right)
  assert.deepEqual(same.left.map(r => r.value), [
    { written: true, value: 0 }, { written: true, value: 12 }, { written: false },
  ])
  const changed = await compare(plan(direct.replace("= height }", "= height * 2 }")))
  assert.equal(changed.left[1].value.value, 12)
  assert.equal(changed.right[1].value.value, 24)
  const local = await compare(plan(source.replace(source.split("\n")[0],
    "function read(data, key) { return key === 'width' ? data[key] : 3 }")))
  assert.equal(local.left[2].value.written, false)
  assert.deepEqual(local.right[2].value, { written: true, value: 3 })
  const arrow = direct.replace("function project(data: any, out: any) {",
    "const project = (data: any) => { const out = {}")
    .replace("out.width = width", "out['width'] = width === 0 ? undefined : width")
  const values = await compare(plan(arrow))
  assert.deepEqual(values.left[0].value, { written: true, undefinedValue: true })
  assert.deepEqual(values.left[2].value, { written: false })
  const named = direct.replace("function project(data: any, out: any) {",
    "function project(data: any, options: any) { const out: X = { id, other: options.flag }")
    .replace('typeof first === "number" ? first : Number(first)', "first.trim()")
    .replace('typeof second === "number" ? second : Number(second)', "second.trim()")
    .replace("Number.isFinite(width)", 'typeof width === "string" && width.startsWith("a")')
    .replace("Number.isFinite(height)", 'typeof height === "string" && height.endsWith("a")')
  const strings = await compare(plan(named, { cases: [{ args: [" abc "] }] }))
  assert.deepEqual(strings.left[0].value, { written: true, value: "abc" })
  assert.deepEqual(strings.right[0].value, { written: false })
  for (const bad of [
    source.replace(source.split("\n")[0], "// missing helper"),
    source.replace(source.split("\n")[0], "function read(d, k) { d[k] = 1; return d[k] }"),
    source.replace(source.split("\n")[0], "function read(d, k) { console.log(k); return d[k] }"),
    source.replace("out: any) {", "out: any) { const read = () => 1"),
    source.replace("out: any) {", "out: any, read: any) {"),
    source.replace("out: any) {", "out: any, Number: any) {"),
    direct.replace("data.width", "data[dynamic]"),
    direct.replace("data.width", "outside.width"),
    direct.replace("out.width", "out[key]"),
    direct.replace("out.width", "out.__proto__"),
    direct.replace("out.width", "out.nested.width"),
    direct.replace("out.width = width", "out.width += width"),
    direct.replace("Number(first)", "first++"),
    direct.replace("Number(first)", "console.log(first)"),
    direct.replace("Number(first)", "other(first)"),
    direct.replace("Number(second)", "Number(first)"),
    direct.replace("Number(first)", "first + prior"),
    direct.replace("Number(first)", "data.other"),
    direct.replace('typeof first === "number" ? first : Number(first)', "Number(3)"),
  ]) assert.throws(() => plan(bad), Error, bad)
  for (const extra of [
    { left: { ...base.left, name: "other" } },
    { right: { ...base.right, file: "other.ts" } },
    { right: { ...base.right, to: 9 } },
    { left: { ...base.left, from: 4 } },
    { right: base.left }, { cases: [{ args: [] }] }, { cases: [{ args: [1,2] }] },
    { cases: [{ args: [0], source: "throw 0" }] },
    { source: "throw 0" },
    { left: { ...base.left, body: "throw 1" } },
  ]) assert.throws(() => plan(direct, extra))
  console.log("OK block comparisons")
}

test().catch(e => { console.error(e); process.exitCode = 1 })
