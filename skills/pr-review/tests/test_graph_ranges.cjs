"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { scan } = require("../scripts/engine/impact/range-contracts.cjs")

function probe(files, edits) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-ranges-"))
  try {
    fs.mkdirSync(path.join(root, "repo"))
    for (const [name, text] of Object.entries(files)) fs.writeFileSync(path.join(root, "repo", name), text)
    const changes = Object.entries(files).map(([name, code]) => ({
      path: name, repo: edits ? edits[name] || [] : code.split("\n").map((_, i) => i + 1),
    }))
    const data = scan(context({ root, files: changes }, "repo"))
    assert.deepEqual(JSON.parse(JSON.stringify(data)), data)
    return data
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
}

const producer = `export const rates = (plans: Record<string, {cap: number}>, keys: string[]) => {
  const rows = {}
  let edge = 0
  keys.forEach(key => {
    rows[key] = { band: { from: edge, to: plans[key].cap } }
    edge = plans[key].cap + 1
  })
  return rows
}`
const consumer = `export function choose(n: number, table: any) {
  return Object.values(table).find(
    ({ band: limits }) => limits.to >= n && n >= limits.from
  )
}`
const call = `import { rates as make } from "./limits"
import { choose as match } from "./lookup"
const read = match
const result = make({}, [])
const alias = result
read(3, alias)
match(4, make({}, []))
match(make({}, []), 4)
function other(make) { return match(3, make({}, [])) }`
const facts = probe({ "limits.ts": producer, "lookup.ts": consumer, "use.ts": call })
assert.equal(facts.length, 1)
const [fact] = facts
assert.equal(fact.owner, "limits.ts@" + producer.indexOf("(plans"))
assert.equal(fact.consumer, "lookup.ts@0")
assert.deepEqual(fact.site, { file: "limits.ts", line: 6, end: 6, start: producer.indexOf("edge = plans") })
assert.deepEqual(fact.check, { file: "lookup.ts", line: 3, end: 3, start: consumer.indexOf("limits.to") })
assert.equal(fact.emit.line, 5)
assert.deepEqual(fact.via.map((s) => s.line), [4, 4, 5, 6])
assert.deepEqual(fact.alternatives.map((path) => path.map((s) => s.line)), [[7, 7]])
assert.deepEqual(fact.lower, ["band", "from"])
assert.deepEqual(fact.upper, ["band", "to"])
assert.equal(fact.step, 1)
assert.equal(fact.kind, "gap")
assert.equal(fact.lowerInclusive, true)
assert.equal(fact.upperInclusive, true)
assert.deepEqual(fact.witness, { upper: 1, nextLower: 2, input: 1.5 })
assert.deepEqual(fact.integerWitness, { upper: 0.5, nextLower: 1.5, input: 1 })

const js = `export function bands(levels, delta) {
  const rows = []
  let start = 0
  for (const cap of levels) {
    rows.push({ start, stop: cap })
    start = cap + 1
  }
  return rows
}
export const find = (table, n) => table.filter(({start: a, stop: b}) => {
  return a <= n && n <= b
})
find(bands([], 1), 2)`

const cases = [
  ["+ 0", "<=", "<=", "overlap"],
  ["", "<", "<", "gap"],
  ["+ 0", "<", "<=", "contiguous"],
  ["- 0", "<=", "<", "contiguous"],
  ["- 1", "<", "<", "overlap"],
  ["+ -2", "<=", "<=", "overlap"],
  ["+ 1e-20", "<=", "<=", "gap"],
  ["+ delta", "<=", "<=", "unknown"],
]
const variants = cases.map(([offset, lower, upper]) =>
  js.replace("+ 1", offset).replace("a <= n && n <= b", `a ${lower} n && n ${upper} b`))
const data = probe(Object.fromEntries(variants.map((code, i) => [i + ".js", code])))
assert.equal(data.length, cases.length)
for (const [i, [, lower, upper, kind]] of cases.entries()) {
  const result = data.find((fact) => fact.site.file === i + ".js")
  assert.equal(result.kind, kind)
  assert.equal(result.lowerInclusive, lower === "<=")
  assert.equal(result.upperInclusive, upper === "<=")
  if (kind === "unknown") assert.equal(result.step, null)
  if (kind === "unknown" || kind === "contiguous") {
    assert.equal(result.witness, null)
    assert.equal(result.integerWitness, null)
    continue
  }
  const { upper: end, nextLower, input } = result.witness
  assert.equal(end + result.step, nextLower)
  assert.equal(lower === "<=" ? nextLower <= input : nextLower < input, kind === "overlap")
  assert.equal(upper === "<=" ? input <= end : input < end, kind === "overlap")
}

const linked = [producer, consumer, "choose(2, rates({}, []))"].join("\n")
// Keep only edits on the calculation, the predicate or its actual route.
const source = { "limits.ts": producer, "lookup.ts": consumer, "use.ts": call }
assert.deepEqual(probe(source, { "limits.ts": [2], "lookup.ts": [4], "use.ts": [8] }), [])
assert.deepEqual(probe({ ...source, "use.ts": "", "use.test.ts": call }, { "use.test.ts": [6] }), [])
assert.deepEqual(probe({ "rates.spec.js": js }), [])
const changedCall = probe(source, { "use.ts": [7] })
assert.equal(changedCall.length, 1)
assert.deepEqual(changedCall[0].via.map((s) => s.line), [7, 7])
assert.deepEqual(changedCall[0].alternatives, [])
assert.equal(probe(source, { "limits.ts": [6] }).length, 1)
assert.equal(probe(source, { "lookup.ts": [3] }).length, 1)
const constant = "const delta = 0.25\n" + linked.replace("+ 1", "+ delta")
const [changedStep] = probe({ "plans.ts": constant }, { "plans.ts": [1] })
assert.equal(changedStep.step, 0.25)
assert.equal(changedStep.offsets[0].line, 1)
const negatives = [
  linked.replace(">= n &&", ">= n ||"),
  linked.replace("&& n", "&& y"),
  linked.replace("limits.from", "other.from"),
  linked.replace("limits.from", "limits.to"),
  linked.replace("edge = plans[key]", "edge = plans[other]"),
  linked.replace("edge = plans", "other = plans"),
  linked.replace("band: {", "other: {"),
  linked.replace("plans[key].cap }", "plans[key].cap, ...other }"),
  linked.replace("keys.forEach", "keys.filter"),
  linked.replace("return rows", "return {}"),
  linked.replace("rows[key]", 'rows["one"]'),
  linked.replace("rows[key]", "rows[fixed]").replace("let edge", 'const fixed = "one"; let edge'),
  linked.replace("rows[key]", "rows[fixed]").replace("let edge", "const fixed = fixed.value; let edge"),
  linked.replace("cap: number", "cap: string"),
  linked.replace("n: number", "n: string"),
  linked.replace("choose(2, rates({}, []))", "choose(rates({}, []), {})"),
  linked.replace("choose(2, rates({}, []))", "const result = rates({}, []); choose(2, {})"),
  linked.replace("return Object", "const Object = fake; return Object"),
  linked.replace("return Object", "table = {}; return Object"),
  linked.replace("return Object.values(table)", "const list = Object.values(table); list.pop(); return list"),
  linked.replace("rows[key]", "edge = 0; rows[key]"),
  linked.replace("const rows", "let rows").replace("return rows", "rows = {}; return rows"),
  js.replace("rows.push", "other.push"),
  js.replace("const rows", "let rows").replace("return rows", "rows = []; return rows"),
  js.replace("find(bands([], 1), 2)", "let r = bands([], 1); r = []; find(r, 2)"),
  js.replace("find(bands([], 1), 2)", "const r = bands([], 1); r.length = 0; find(r, 2)"),
]
assert.deepEqual(probe(Object.fromEntries(negatives.map((code, i) => ["negative-" + i + ".ts", code]))), [])
console.log("OK")
