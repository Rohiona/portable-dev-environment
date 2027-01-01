"use strict"

const assert = require("node:assert/strict")
const { probeFiles } = require("./observation-fixture.cjs")
const observe = require("../scripts/engine/parts/interval-observations.cjs")

function probe(code, edits, file = "rates.ts") {
  const qs = probeFiles(observe, typeof code === "string" ? { [file]: code } : code, edits)
  assert.doesNotMatch(JSON.stringify(qs), /notForDisplay|privateName/)
  return qs
}

const read = `function fee(table, x: number) {
  return Object.values(table).find(
    ({ band }) => band.start <= x && x <= band.stop
  )?.rate ?? 0
}`
const closed = probe(read)
assert.deepEqual(closed.map(q => q.kind), ["区間の両端"])
assert.match(closed[0].ask, /両端|上限|下限/)
assert.match(closed[0].ask, /複数|重複|重な/)
assert.deepEqual(probe(read, [1]), [])
assert.deepEqual(probe(read, undefined, "rates.test.ts"), [])
const reverse = read.replace("band.start <= x && x <= band.stop", "band.stop >= x && x >= band.start")
assert.equal(probe(reverse).length, 1)
for (const other of [
  "band.start <= x && x < band.stop",
  "band.start < x && x <= band.stop",
  "band.start <= x && y <= band.stop",
  "band.start <= x && x <= other.stop",
  "band.start <= x && x <= band.start",
  "band.start <= measure() && measure() <= band.stop",
  "band.start <= x || x <= band.stop",
  "0 <= x && x <= 1",
  "band.start <= x && x <= settings.limit"
]) assert.deepEqual(probe(read.replace("band.start <= x && x <= band.stop", other)), [], other)
assert.deepEqual(probe("const within = (band, x) => band.start <= x && x <= band.stop"), [])

const build = `export function rates(knots) {
  const result = {}
  let edge = 0
  knots.forEach((key) => {
    result[key] = { band: { start: edge, stop: knots[key].end } }
    edge = knots[key].end + 1
  })
  return result
}`
const linked = {
  "bands.ts": build,
  "cost.ts": "export " + read,
  "quote.ts": `import { rates as list } from "./bands"
import { fee } from "./cost"
export const quote = (knots, n) => fee(list(knots), n)`
}
const gap = qs => qs.find(q => q.kind === "区間の隙間")
const q = gap(probe(linked))
assert(q)
assert.deepEqual(q.sites.map(s => s.ref).sort(), [
  "repo/src/bands.ts:5", "repo/src/bands.ts:6", "repo/src/cost.ts:3"
])
assert.match(q.ask, /上限.*小数/)
assert.match(q.ask, /入力.*小数/)
assert.match(q.fact, /1/)
assert(gap(probe(linked,[6])))
assert(gap(probe(linked,[3])))
assert(!gap(probe(linked, [2])))
for (const b of [
  build.replace(" + 1", ""),
  build.replace(" + 1", " + 0"),
  build.replace(" + 1", " - 1"),
  build.replace(" + 1", " + unknown"),
  build.replace("edge = knots", "const different = knots"),
  build.replace("edge = knots[key]", "edge = knots[other]"),
  build.replace("band:", "other:"),
  build.replace("return result", "return {}"),
  build.replace("knots.forEach", "knots.filter"),
])
  assert(!gap(probe({ ...linked, "bands.ts": b })), b)
assert(!gap(probe({ ...linked, "quote.ts": linked["quote.ts"].replace("list(knots)", "knots") })))
assert(!gap(probe({ ...linked, "quote.ts": linked["quote.ts"].replace("fee(list(knots), n)", "fee(knots, list(knots))") })))

function shifted(delta) {
  return gap(probe({ ...linked, "bands.ts": build.replace("+ 1", "+ " + delta) }))
}
for (const [delta, examples] of [
  [1, [[10, 10.5], [9.5, 10]]],
  [0.001, [[10, 10.0005], [9.9995, 10]]],
]) {
  const item = shifted(delta)
  for (const [end, input] of examples) {
    assert(item.ask.includes("上限 " + end + "・入力 " + input))
    assert(end < input && input < end + delta)
  }
}
assert.doesNotMatch(shifted(1e-20).ask, /上限 10・入力 10/)
assert.equal(gap(probe({ ...linked, "bands.ts": build.replace("stop: knots[key].end", "stop: knots[key].end, ...overrides") })), undefined)
assert(!gap(probe({ ...linked, "bands.ts": build.replace("const result = {}", "let result = {}").replace("  return result", "  result = {}\n  return result") })))
const scores = `function bandList(levels: number[]) {
  const rows = []
  let from = 0
  for (const level of levels) {
    rows.push({ from, to: level })
    from = level + 2
  }
  return rows
}
function select(rows, n) {
  return rows.filter(({from: low, to: high}) => high >= n && low <= n)
}
const data = bandList([20, 40])
select(data, 21)`
assert.equal(probe(scores).length, 2)
assert.deepEqual(probe(scores.replace("level + 2", "level + 0").replace("high >= n", "high > n")), [])
assert.deepEqual(probe(scores.replace("rows.push", "logs.push")).map(q => q.kind), ["区間の両端"])

// A string concatenation or a text-sort predicate does not imply
// arithmetic gaps. No numeric probe should be proposed in those cases.
const stamps = build.replace("knots)", "knots: { [key:string]: {end: string} })")
                    .replace("(key)", "(key: string)")
assert(!gap(probe({ ...linked, "bands.ts": stamps })))
assert.deepEqual(probe(read.replace("x: number", "x: string")), [])
