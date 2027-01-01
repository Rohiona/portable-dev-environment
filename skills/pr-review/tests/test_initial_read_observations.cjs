"use strict"

const assert = require("node:assert/strict")
const { probeFiles } = require("./observation-fixture.cjs")
const observe = require("../scripts/engine/parts/initial-read-observations.cjs")

function probe(text, changes = null, file = "sample.tsx") {
  const qs = probeFiles(observe, { [file]: text }, changes)
  for (const q of qs) {
    assert.equal(q.kind, "初回参照")
    assert.match(q.ask, /初回.*取得.*更新/)
    assert.doesNotMatch(JSON.stringify(q), /PRIVATE|secret/)
    assert(q.sites.length + q.peers.length <= 4)
    assert.equal(q.fact.split("repo/").length - 1, 1)
  }
  return qs
}

const sample = `import { useState as state, useEffect as effect } from "react"
function Surface({ alt }) {
  const secret = useSource()
  const [value, update] = state<number | undefined>(
    () => (secret()?.view ?? alt)?.height
  )
  effect(() => {
    const current = secret()?.view ?? alt
    const sync = () => update(current.height)
    sync()
    listen(sync)
  }, [secret])
  return <span>{value}</span>
}`
const [q] = probe(sample, [5])
assert.deepEqual(q.sites, [{ ref: "repo/src/sample.tsx:5" }])
assert(q.peers.includes("repo/src/sample.tsx:8"))
assert(q.peers.includes("repo/src/sample.tsx:9"))
assert.deepEqual(probe(sample)[0].sites.map((s) => s.ref.split(":").at(-1)), ["5", "8", "9"])
assert.equal(probe(sample, [4]).length, 1)
assert.equal(probe(sample, [7]).length, 1)
assert.equal(probe(sample, [8]).length, 1)
assert.equal(probe(sample, [9]).length, 1)
assert.equal(probe(sample, [10]).length, 1)
assert.deepEqual(probe(sample, [11, 13]), [])
assert.deepEqual(probe(sample, []), [])
assert.deepEqual(probe(sample, null, "sample.spec.tsx"), [])
const refSample = `import * as UI from "react"
function Test({ source }) {
  const [height, update] = UI.useState(source.current?.height ?? 0)
  UI.useLayoutEffect(() => { update(source.current.height) }, [])
  return <div>{height}</div>
}`
assert.equal(probe(refSample).length, 1)
assert.equal(probe(refSample.replace("* as UI", "UI")).length, 1)
assert.equal(probe(refSample.replace("source.current?.height ?? 0", "source.current ? source.current.height : 0")).length, 1)
assert.equal(probe(refSample.replace("source.current?.height ?? 0", "source.current?.height")).length, 1)
for (const branch of ["source.current == null ? 0 : source.current.height", "source.current !== undefined ? source.current.height : 0"]) {
  assert.equal(probe(refSample.replace("source.current?.height ?? 0", branch)).length, 1)
}
const duplicate = sample.replace("() => update(current.height)", "() => { update(current.height); update(current.height) }")
assert.equal(probe(duplicate).length, 1)
const lazy = sample.replace("() => (secret()?.view ?? alt)?.height",
  "() => { const view = secret()?.view || alt; return view.height }")
assert.equal(probe(lazy).length, 1)
for (const example of [
  sample.replace("react", "custom"),
  sample.replace("const current = secret()", "const current = other()"),
  sample.replace("effect(() => {", "effect(() => { const secret = other"),
  sample.replace("effect(() => {", "effect(() => { const update = other"),
  sample.replace("    sync()", "    // only on a future event"),
  sample.replace("  effect(() => {\n    const current = secret()?.view ?? alt",
    "  const current = secret()?.view ?? alt\n  effect(() => {"),
  sample.replace("update(current.height)", "save(current.height)"),
  sample.replace("update(current.height)", "update(50)"),
  sample.replace("update(current.height)", "update(current.width)"),
  sample.replace("() => (secret()?.view ?? alt)?.height", "() => undefined"),
  sample.replace("() => (secret()?.view ?? alt)?.height", "() => secret().view.height"),
  refSample.replace("source.current?.height ?? 0", "0"),
  refSample.replace("source.current?.height ?? 0", "ready ? source.current.height : 0"),
  refSample.replace("UI.useLayoutEffect", "other.useLayoutEffect"),
  refSample.replace("update(source.current.height)", "return () => update(source.current.height)"),
]) assert.deepEqual(probe(example), [], example)
console.log("OK")
