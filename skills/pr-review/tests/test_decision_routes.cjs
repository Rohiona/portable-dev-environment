"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { scan } = require("../scripts/engine/impact/decision-routes.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-decisions-"))
function put(side, file, text) {
  fs.mkdirSync(path.join(root, side), { recursive: true })
  fs.writeFileSync(path.join(root, side, file), text)
}
try {
  put("repo", "choose.ts", [
    "export function choose({kind: tag}: {kind: string}) {",
    "  switch (tag) {",
    '    case "cold": return { n: 1, fixed: 9 }',
    '    case "warm": return { n: 2, fixed: 9 }',
    "    default: return { n: 0, fixed: 9 }",
    "  }",
    "}",
  ].join("\n"))
  const main = [
    'import { choose as read } from "./choose"',
    "// 🌐",
    "export function run(row: {kind: string}, other: {kind: string}) {",
    "  const {kind: key} = row",
    "  const {n: chosen} = read(row)",
    '  if ("cold" === key) return chosen + 1',
    '  if (key === "warm") return read(other).fixed',
    "  return -1",
    "}",
    "export function extra(source: {kind: string}) {",
    "  read(source)",
    '  return source.kind === "x" || source.kind === "y" ? read(source).n : 0',
    "}",
    "export function update(input: {kind: string}) {",
    "  const alias = input",
    '  alias.kind = "cold"',
    '  return input.kind === "cold" || input.kind === "warm" ? 1 : 0',
    "}",
    "export function lookup(key: number) {",
    '  return key === 1 ? read({kind: "cold"}).n : key === 2 ? 2 : 0',
    "}",
  ].join("\n")
  put("repo", "main@2 (sample).ts", main)
  put("before", "main@2 (sample).ts", "export const empty = 0")
  const spec = { root, files: [{ path: "main@2 (sample).ts", repo: [3, 7], before: [1] }] }
  const data = scan(context(spec, "repo"))
  assert.deepEqual(JSON.parse(JSON.stringify(data)), data)
  const { points, routes, sources } = data
  assert.deepEqual(points.map((p) => p.kind), ["switch", "if", "ternary", "ternary", "ternary"])
  const [choice, run, extra, update, lookup] = points
  assert.equal(run.site.changed, false)
  assert.equal(run.touched, true) // Second early return changed.
  assert.deepEqual(run.values, { '"cold"': "chosen + 1", '"warm"': "read(other).fixed" })
  assert.equal(run.default, "-1")
  assert.equal(run.root, JSON.stringify(["main@2 (sample).ts@" + main.indexOf("row:"), "kind"]))
  assert.deepEqual(sources[run.root], {
    site: { file: "main@2 (sample).ts", line: 3, end: 3, changed: true },
    base: "row",
    fields: ["kind"],
  })
  assert.equal(update.traceable, false)
  assert.equal(update.root, null)
  assert.deepEqual(update.origins, [])

  // Keep disjoint alternatives, invariant outputs and calls with other arguments
  // in the raw routes. Each binding is specific to the invocation that was traced.
  assert.equal(routes.length, 5)
  const [cold, warm, x, y, unresolved] = routes
  assert.deepEqual([cold.start, cold.end, cold.label], [run.id, choice.id, '"cold"'])
  assert.deepEqual(cold.steps.map((s) => s.kind), ["operation", "binding", "call", "callee"])
  assert.deepEqual(cold.fields, ["n"])
  assert.deepEqual(cold.outputs, ["1", "2"])
  assert.equal(cold.fallback, "0")
  assert.equal(cold.binding, run.root)
  assert.equal(sources[warm.binding].base, "other")
  assert.deepEqual(warm.outputs, ["9", "9"])
  assert.deepEqual([x.binding, y.binding], [extra.root, extra.root])
  assert.deepEqual(choice.origins, [choice.root, run.root, warm.binding, extra.root])
  assert.equal(unresolved.start, lookup.id)
  assert.equal(Object.hasOwn(unresolved, "binding"), false)
  assert.deepEqual(new Set(Object.keys(sources)), new Set([...choice.origins, lookup.root]))
  assert.deepEqual(scan(context(spec, "before")), { points: [], routes: [], sources: {} })

  // A long result chain must fail explicitly instead of publishing a partial graph.
  const chain = Array.from({ length: 45 }, (_, i) => "const v" + (i + 1) + " = v" + i)
  put("before", "main@2 (sample).ts", [
    "export function long(input: number) {",
    "const v0 = 1",
    ...chain,
    "return input === 1 ? v45 : input === 2 ? 2 : 3",
    "}",
  ].join("\n"))
  assert.throws(() => scan(context(spec, "before")), /traversal limit/)
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
