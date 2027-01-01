"use strict"

const assert = require("node:assert/strict")
const { probeFiles, hasRef } = require("./observation-fixture.cjs")
const observe = require("../scripts/engine/parts/parallel-use-observations.cjs")

const first = `import { build, select } from "./api"
import Box from "ui-kit"
import { useRef, useEffect } from "react"
export function First({ id }) {
  const handle = useRef(null)
  const data = build(id)
  const row = (data[id] ?? data["FALLBACK_DO_NOT_ECHO"]).value
  useEffect(() => {
    handle.current?.refresh()
  }, [row])
  return <Box ref={handle} options={{ view: { row } }} />
}`
const second = `import { build as source, select } from "./index"
import Panel from "ui-kit"
import { useRef, useEffect as runEffect } from "react"
export function Second({ id }) {
  const element = useRef(null)
  const selected = !id ? 0 : select(source(id), id)
  const previous = useRef(selected)
  runEffect(() => {
    if (previous.current !== selected) {
      previous.current = selected
      element.current?.refresh()
    }
  }, [selected])
  return <Panel ref={element} options={{ view: { row: selected } }} />
}`
function run(a = first, b = second, lines, extra = {}) {
  const files = {
    "a.tsx": a,
    "b.tsx": b,
    "api.ts": "export function build(x) {return x}; export function select(x, k) { return x[k].value }",
    "index.ts": 'export { build, select } from "./api"',
    ...extra,
  }
  const qs = probeFiles(observe, files, lines)
  assert.doesNotMatch(JSON.stringify(qs), /FALLBACK_DO_NOT_ECHO/)
  return qs
}
const [paths, update] = run(first, second, { "a.tsx": [7, 9], "b.tsx": [6, 9] })
assert.equal(paths.kind, "値の経路")
assert.equal(update.kind, "更新条件")
assert.match(paths.ask, /同じ入力/)
assert.match(update.ask, /初回/)
assert.deepEqual(paths.sites.map(x => x.ref).sort(), ["repo/src/a.tsx:7", "repo/src/b.tsx:6"])
assert(hasRef(update, "repo/src/b.tsx:7"))
assert.deepEqual(run().map(q => q.kind), ["値の経路", "更新条件"])

// Both consumers must have an edit on the relevant path.
assert.deepEqual(run(first, second, { "a.tsx": [7, 9], "b.tsx": [1, 3] }), [])
assert.deepEqual(run(first, second, { "api.ts": [1] }), [])
assert.deepEqual(run(first, second.replace('from "ui-kit"', 'from "other-kit"')), [])
assert.deepEqual(run(first, second.replace("import Panel", "import { Panel }")), [])
assert.deepEqual(run(first, second.replace("options=", "other=")), [])
assert.deepEqual(run(first, second.replace("view:", "other:")), [])
assert.deepEqual(run(first, second.replace("row: selected", "column: selected")), [])
assert.deepEqual(run(first, second.replace("const element", "const source = x => x; const element")), [])
assert.deepEqual(run(first, second.replace("source(id)", "missing(id)")), [])
assert.deepEqual(run(first.replace("const data", "let data"), second), [])
assert.deepEqual(run(first, second.replace("selected } }} />", "selected } }} {...override} />")), [])
assert.deepEqual(run(first, second.replace("selected } }} />", "selected } }} options={{}} />")), [])
assert.deepEqual(run(first.replaceAll("useEffect", "notAnEffect"), second.replace("useEffect", "notAnEffect")).map(q => q.kind), ["値の経路"])
const unchanged = run(first, second, {"a.tsx": [9], "b.tsx": [9]})
assert.deepEqual(unchanged.map(q => q.kind), ["更新条件"])

// The update must use that JSX component's ref, value, hook and method.
for (const [from, to] of [
  ["ref={element}", "ref={other}"],
  ["[selected]", "[id]"],
  ["refresh()", "reset()"],
  ["previous.current !== selected", "ready"],
  ["useEffect as runEffect", "useLayoutEffect as runEffect"],
  ["element.current?.refresh()", "if (id) element.current?.refresh()"],
]) assert.deepEqual(run(first, second.replace(from, to)).map(q => q.kind), ["値の経路"])
const aligned = first.replace('(data[id] ?? data["FALLBACK_DO_NOT_ECHO"]).value', "select(data, id)")
assert.deepEqual(run(aligned, second).map(q => q.kind), ["更新条件"])
assert.deepEqual(run(aligned, second.replace("if (previous.current !== selected)", "")), [])


// Group the same discrepancy once, preserving all consumer references.
const three = run(first, second, undefined, {"c.tsx": second.replace("Second", "Third")})
assert.deepEqual(three.map(q => q.kind), ["値の経路", "更新条件"])
for (const q of three) assert(hasRef(q, "repo/src/c.tsx:6"))
const repeated = first.replace("  return <Box", "  if (id) return <Box ref={handle} options={{view:{row}}} />\n  return <Box")
const both = run(repeated, second)
assert.equal(both.length, 2)
for (const q of both) {
  assert(hasRef(q, "repo/src/a.tsx:11"))
  assert(hasRef(q, "repo/src/a.tsx:12"))
}
const mixed = first.replace('(data[id] ?? data["FALLBACK_DO_NOT_ECHO"]).value', "id ? select(data,id) : data[id]")
assert.deepEqual(run(mixed, second).map(q => q.kind), ["更新条件"])
const bothCalls = second.replace("  return <Panel", "  runEffect(() => element.current?.refresh(), [selected])\n  return <Panel")
assert.deepEqual(run(aligned, bothCalls), [])
