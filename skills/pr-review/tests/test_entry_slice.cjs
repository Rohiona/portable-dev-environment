"use strict"

const assert = require("node:assert/strict")
const { traceEntry } = require("../scripts/engine/parts/entry-slice.cjs")

const source = `const Panel = ({ value, status }) => {
  const chosen = status ? value.states?.[status] : value.label
  return <Badge source={chosen} />
}
export const Badge = ({ source }) => {
  const kind = classify(source)
  useEffect(() => {
    if (kind !== "hidden") notify(source)
  }, [source])
  return null
}
export default Panel`
const origins = [
  { kind: "入力引数", line: 6 },
  { kind: "分割代入", line: 5 },
  { kind: "JSX の呼び出し元", line: 3 },
  { kind: "定数の宣言", line: 2 },
  { kind: "分割代入", line: 1 },
]
const trace = (text, options = {}) =>
  traceEntry(text, "src/Panel.tsx", { decision: 6, sink: 8, op: "notify", origins, ...options })

const expected = {
  entry: "Panel",
  inner: "Badge",
  exportedAs: "default",
  entryStart: 1,
  read: 2,
  forward: 3,
  decision: 6,
  sink: 8,
  input: "value.label",
  attr: "source={chosen}",
}
function check(text, fields) {
  const route = trace(text)
  assert.ok(route)
  for (const [key, value] of Object.entries(fields)) assert.equal(route[key], value, key)
}
check(source, { ...expected, conditional: true })
const named = source
  .replace("const Panel", "export const Panel")
  .replace("status ? value.states?.[status] : ", "")
  .replace("export default Panel", "")
check(named, { ...expected, exportedAs: "Panel", conditional: false })
const renamed = named
  .replace("{ value, status }", "{ value: record }")
  .replace("value.label", "record.label")
  .replace("({ source })", "({ source: data })")
  .replaceAll("(source)", "(data)")
check(renamed, { ...expected, exportedAs: "Panel" })
const declarations = named
  .replace("const Panel = ({ value, status }) =>", "function Panel({ value, status })")
  .replace("const Badge = ({ source }) =>", "function Badge({ source })")
check(declarations, { ...expected, exportedAs: "Panel" })

assert.equal(trace(source, { op: "different" }), null)
assert.equal(trace(source.replace("notify(source)", "notify(source); notify(source)")), null)
assert.equal(trace(source.replace("classify(source)", "classify(source) || classify(source)")), null)
// A sibling property is not evidence for the recorded input.
const sibling = source.replace("return <Badge source={chosen}", "const other = value.note; return <Badge source={other}")
assert.equal(trace(sibling), null)
assert.equal(trace(source, { origins: origins.filter((o) => o.line !== 3) }), null)
assert.equal(trace(source.replace("export default Panel", "")), null)
assert.equal(trace(source.replace("return <Badge", "const Badge = Alternate; return <Badge")), null)
assert.equal(trace(source.replace("source={chosen}", "source={chosen} {...more}")), null)
// The saved input slice may have hit its limit before listing another caller.
assert.equal(trace(source + "\nexport const Row = ({ data }) => <Badge source={data.label} />"), null)
console.log("OK JSX entry selection and ambiguous callers")
