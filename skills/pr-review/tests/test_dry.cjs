"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { execFileSync } = require("node:child_process")
const { load } = require("../scripts/engine/ast-try/lib.cjs")
const collect = require("../scripts/engine/parts/dry.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-dry-"))
const prior = process.env.DIRS
const bound = `export function clamp(n: number) {
  if (n < 0) return 0
  if (n > 1) return 1
  return Math.round(n * 100) / 100
}`
const fields = `export function project(data: any, out: any) {
  const first = read(data, 'width')
  const width = typeof first === 'number' ? first : Number(first)
  if (Number.isFinite(width)) out.width = width
  const second = read(data, "height")
  const height = typeof second === 'number' ? second : Number(second)
  if (Number.isFinite(height)) out.height = height
  return out
}`
const getter = "export const prop = (value: any) => value.name ?? ''"
const guard = "export function check(n: number) { if (n < 0) return; return n }"
const jsx = "export const Card = (p: any) => <b>{p.size && format(p.size * 2)}</b>"
const helpers = `export function prepare(record: any) {
  const label = record.displayName.trim().toLowerCase()
  const rank = Math.max(0, Math.round(record.rawScore / 10))
  if (!label || !Number.isFinite(rank)) return null
  return buildRow(label, rank)
}`
const swatch = `export const swatch = (labels: string, palette: any) =>
  labels.split("/").map(key => available(palette, key) ? palette[key] : "gray")`
const tree = {
  "lib/swatch.ts": swatch,
  "lib/swatchAlt.ts": swatch.replace("available(palette, key)", "key in palette"),
  "lib/swatchOther.ts": swatch.replace('"/"', '"-"').replace("palette[key]", "palette[0]"),
  "feature/select.ts": `export function select(names: string, colors: any) {
    if (!names) return []
    return names.split("/").map(label => {
      return colors != null && typeof colors[label] === "string" ? colors[label] : "gray"
    })
  }`,
  "feature/round.ts": `export function fixed(raw: number) { return Math.floor(raw * 10) / 10 }
    export const rounded = (n: number) => Math.floor(n * 10) / 10`,
  "feature/wrapper.ts": "class Canvas {\n" + fields.replace("export function ", "") + "\n}",
  "feature/flat.ts": fields.replaceAll("\n", "; ").replace("{; ", "{ "),
  "feature/untied.ts": fields.replace(/typeof (first|second) === 'number' \? (first|second) : Number\((first|second)\)/g, "readDefault()"),

  "lib/shared.ts": bound,
  "feature/new.ts": `// New implementation
export const narrow = (value:number) => {
  if(value<0) return 0;
  if(value>1) return 1;
  return Math.round(value * 100)/100;
};`,
  "feature/third.ts": bound,
  "feature/usage.ts": "import {clamp} from '../lib/shared'; export const v = clamp(1)",
  "feature/different.ts": bound.replace("100) /", "10) /"),
  "other/scope.ts": bound.replace("n * 100", "external * 100"),
  "other/plus.ts": bound.replace("n * 100", "n + 100"),
  "tests/sample.ts": bound,
  "fixtures/data.ts": bound,
  "feature/example.spec.ts": bound,
  "feature/project.ts": fields,
  "feature/unrelated.ts": fields.replaceAll(/Number\.isFinite\(.*?\)/g, "ready"),
  "feature/defaults.ts": fields.replace("'width')", "'width', 'short')").replace('"height")', '"height", "tall")'),
  "feature/near.ts": fields.replace("Number(second)", "String(second)"),
  "feature/negative.ts": fields.replace("Number(second)", "Number(first)"),
  "feature/keys.ts": fields.replace("read(data, 'width')", "data['width']")
    .replace('read(data, "height")', "data['height']"),
  "feature/props.ts": fields.replace("read(data, 'width')", "data.width")
    .replace('read(data, "height")', "data.height"),
  "feature/mutable.ts": "export let rounded = (n: number) => Math.floor(n * 10) / 10",
  "feature/local.ts": `export const scale = (base: number, ratio: number) => {
    const p = Math.max(base, ratio)
    return [p].map(base => base * ratio)
  }`,
  "lib/local.ts": `export const boost = (x: number, y: number) => {
    const m = Math.max(x, y)
    return [m].map(n => n * y)
  }`,
  "other/capture.ts": `export const boost = (x: number, y: number) => {
    const m = Math.max(x, y)
    return [m].map(n => x * y)
  }`,
  "feature/types.ts": `export const compute = (value: any) => {
    const local = value.value * 3
    return Math.round(local * 100) / 100
  }`,
  "lib/types.ts": `export const compute = (amount: any) => {
    const x = amount.amount * 3
    return Math.round(x * 100) / 100
  }`,
  "feature/ordinary.tsx": [getter, guard, jsx].join("\n"),
  "lib/ordinary.tsx": [getter, guard, jsx].join("\n"),
  "feature/record.ts": helpers.replace("prepare", "render").replace("Math.round", "Math.floor"),
  "lib/record.ts": helpers,
  "lib/unrelated.ts": `export function list(record: any) {
    const label = record.displayName, rank = record.rawScore
    if (Number.isFinite(rank)) return label.trim()
    return buildRow(Math.round(rank / 10), Math.max(0, rank))
  }`,
}

try {
  for (const [file, text] of Object.entries(tree)) {
    const dest = path.join(root, file)
    fs.mkdirSync(path.dirname(dest), { recursive: true })
    fs.writeFileSync(dest, text)
  }
  process.env.DIRS = "."
  const L = load(root)
  const sources = new Map(L.srcs.map(src => [L.rel(src.fileName), src]))
  function patch(...entries) {
    const files = new Map()
    for (const [file, line] of entries)
      files.set(file, (files.get(file) || "===== " + file + "\n") + line + " + changed\n")
    return [...files.values()].join("")
  }
  function inspect(entries, pairs = []) {
    const diff = patch(...entries)
    const result = collect(L, diff, sources, pairs)
    assert.deepEqual(result.warnings, [])
    assert.deepEqual(result, collect(L, diff, sources, pairs))
    for (const { left, right, others = [] } of result.issues) {
      assert.notDeepEqual(left, right)
      assert(entries.some(([file, line]) => file === left.file && left.from <= line && line <= left.to))
      for (const side of [left, right, ...others]) {
        assert(side.from >= 1 && side.to >= side.from && side.to <= tree[side.file].split("\n").length)
        assert.deepEqual(Object.keys(side).sort(), ["file", "from", "name", "to"])
      }
    }
    return result.issues
  }
  const changed = [["feature/new.ts", 3], ["feature/third.ts", 1]]
  const both = inspect(changed)
  const exact = both.find(t => t.kind === "exact")
  assert.deepEqual(exact.right, { file: "lib/shared.ts", name: "clamp", from: 1, to: 5 })
  assert.deepEqual([exact.left.file, exact.others[0].file].sort(), ["feature/new.ts", "feature/third.ts"])
  assert.equal(exact.others.length, 1)
  assert.equal(both.length, 2)
  assert.equal(both.find(t => t.kind === "similar").right.file, "feature/different.ts")
  assert.deepEqual(inspect([["feature/new.ts", 1]]), [])
  assert.deepEqual(inspect([["feature/ordinary.tsx", 1], ["feature/ordinary.tsx", 2], ["feature/ordinary.tsx", 3]]), [])
  assert.deepEqual(inspect([["feature/types.ts", 2]]), [])
  const shadow = inspect([["feature/local.ts", 3]])
  assert.equal(shadow.length, 1)
  assert.equal(shadow[0].kind, "exact")
  assert.equal(shadow[0].right.file, "lib/local.ts")
  assert(!shadow[0].others)
  assert.deepEqual(inspect([["feature/project.ts", 6]]).filter(t => t.kind === "block"), [{
    kind: "block",
    left: { file: "feature/project.ts", name: "project", from: 5, to: 7 },
    right: { file: "feature/project.ts", name: "project", from: 2, to: 4 },
  }])
  for (const [file, line] of [["project", 8], ["near", 6], ["negative", 7], ["unrelated", 7], ["defaults", 5]]) {
    assert(!inspect([["feature/" + file + ".ts", line]]).some(t => t.kind === "block"))
  }
  const projected = inspect([["feature/select.ts", 4]])
  assert.equal(projected.length, 1)
  assert.equal(projected[0].kind, "similar")
  assert.deepEqual([projected[0].right.file, ...projected[0].others.map(t => t.file)].sort(),
    ["lib/swatch.ts", "lib/swatchAlt.ts"])
  const bothChanged = inspect([["feature/round.ts", 1], ["feature/round.ts", 2]])
  assert.equal(bothChanged.length, 1)
  assert.equal(bothChanged[0].kind, "exact")
  assert.equal(bothChanged[0].right.from, 2)
  assert(!bothChanged[0].others)
  for (const file of ["keys", "props"]) {
    assert(inspect([["feature/" + file + ".ts", 4]]).some(t => t.kind === "block"))
  }
  assert(inspect([["feature/wrapper.ts", 4]]).some(t => t.kind === "block" && t.left.name === "project"))
  assert(!inspect([["feature/untied.ts", 6]]).some(t => t.kind === "block"))
  const flat = collect(L, patch(["feature/flat.ts", 1]), sources)
  assert(!flat.issues.some(t => t.kind === "block"))
  assert.equal(flat.warnings.length, 1)
  const lexical = ["lib/record.ts", "lib/unrelated.ts"].map(file =>
    [sources.get("feature/record.ts").statements[0], sources.get(file).statements[0], 0.7824])
  const candidates = inspect([["feature/record.ts", 3]], lexical)
  assert.equal(candidates.length, 1)
  assert.equal(candidates[0].kind, "similar")
  assert.equal(candidates[0].right.file, "lib/record.ts")
  assert.equal(candidates[0].score, 0.782)
  assert(!candidates[0].others)
  const diff = path.join(root, "diff")
  fs.writeFileSync(diff, patch(...changed, ["feature/record.ts", 3]))
  const run = (...args) => JSON.parse(execFileSync(process.execPath, [
    require.resolve("../scripts/engine/parts/parts2.cjs"), root, diff, ...args,
  ]))
  const ordinary = run(), observed = run("--observations")
  assert(!("dry" in ordinary))
  assert.deepEqual(ordinary.groups, observed.groups)
  assert.deepEqual(observed.dry.warnings, [])
  assert(observed.dry.issues.some(t => t.kind === "exact" && t.right.file === "lib/shared.ts"))
  assert(observed.dry.issues.some(t => t.kind === "similar" && t.right.file === "lib/record.ts"))
  assert(observed.groups.some(g => g.note.some(note => note.includes("lib/record.ts"))))
  console.log("OK")
} finally {
  if (prior === undefined) delete process.env.DIRS
  else process.env.DIRS = prior
  fs.rmSync(root, { recursive: true, force: true })
}
