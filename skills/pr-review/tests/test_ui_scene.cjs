"use strict"

const assert = require("node:assert/strict")
const { spawnSync } = require("node:child_process")
const path = require("node:path")
const worker = path.resolve(__dirname, "../scripts/engine/ui-probe.cjs")

function render(source, ...scenarios) {
  return renderWithMocks({}, source, ...scenarios)
}

function renderWithMocks(mocks, source, ...scenarios) {
  const entry = "screen.tsx"
  const input = { entry, reactVersion:"18.3.1", mocks, files: { [entry]: source }, cases: scenarios.map(scene => ({ args: [scene] })) }
  const child = spawnSync(process.execPath, ["--no-warnings", worker], {
    input: JSON.stringify(input), encoding: "utf8", timeout: 15000,
  })
  assert.equal(child.status, 0, child.error?.message ?? child.stderr)
  assert.equal(child.stderr, "")
  const result = JSON.parse(child.stdout)
  assert.equal(result.ok, true, result.error)
  assert.equal(result.runtime, "quickjs-react-jsdom")
  assert.equal(result.results.length, scenarios.length)
  return result.results.map(({ frames, loaded }, i) => {
    assert.deepEqual(loaded, [entry])
    assert.equal(frames.length, scenarios[i].steps.length + 1)
    return frames
  })
}

// Re-rendering with the same callback marker must not change its identity,
// and later mutation must not rewrite a previously observed argument.
const marker = { $callback: "write" }
const press = { op: "click", selector: "button" }
const [changes, fresh] = render(`import {useRef} from "react"
export default function Draft({actions, title}) {
  const first = useRef(actions.save)
  return <button onClick={()=>{
    const value = {title}
    actions.save(value, first.current === actions.save)
    value.title = "later"
  }}>Save</button>
}`, {
  props: {actions: {save: marker}, title: "first"},
  steps: [press, {op: "render", props: {actions: {save: marker}, title: "next"}}, press],
}, { props: {actions: {save: marker}, title: "new scene"}, steps: [] })
assert.deepEqual(changes[1].callbacks.write, [[{title:"first"}, true]])
assert.deepEqual(changes.at(-1).callbacks.write, [[{title:"first"}, true],[{title:"next"}, true]])
assert.deepEqual(fresh[0].callbacks.write, [])

// The input event must reach React's change plugin, then a second event must
// see the newly rendered handler, not one closed over the previous value.
const [form] = render(`import React, { useState } from "react"
export default function Form() {
  const [value, setValue] = useState("idle")
  return <div><input id="word" value={value} onChange={e => setValue(e.target.value)} />
    <button id="submit" onClick={() => alert(value)}>submit</button><span>{value}</span></div>
}`, {
  steps: [{ op: "input", selector: "#word", value: "hello" }, { op: "click", selector: "#submit" }],
})
assert.deepEqual(form[0].visible, ["submit", "idle"])
assert.deepEqual(form[1].visible, ["submit", "hello"])
assert.deepEqual(form[2].alerts, ["hello"])

// Both pages mount the same component. Completing the earlier request last
// reproduces a stale view. Cleanup can cancel it before the next response.
const item = { $location: "pathname" }
const initial = { url: "/a" }
const navigate = { op: "navigate", url: "/b" }
const second = { op: "resolve", index: 1, value: { title: "B" } }
const first = { op: "resolve", index: 0, value: { title: "A" } }
const [stale, aborted] = render(`import { useState, useEffect } from "react"
export default function Results({ item, cancel = false }) {
  const [value, setValue] = useState("loading")
  useEffect(() => {
    const ac = new AbortController()
    fetch("/data" + item, {signal: ac.signal}).then(r => r.json()).then(body => setValue(body.title))
    return () => { if (cancel) ac.abort() }
  }, [item, cancel])
  return <p>{value}</p>
}`,
  { initial, props: { item }, steps: [navigate, second, first] },
  { initial, props: { item, cancel: true }, steps: [navigate, second] },
)
assert.deepEqual(stale[1].requests.map(r => r.url), ["/data/a", "/data/b"])
assert.deepEqual(stale[2].requests.map(r => r.status), ["pending", "ok"])
assert.deepEqual(stale.map(f => f.text), ["loading", "loading", "B", "A"])
assert.equal(stale[3].url, "/b")
// The effect has no rejection handler. Observe the abort itself, without
// assuming that QuickJS reports the same diagnostics as a full browser.
assert.deepEqual(aborted[1].requests.map(r => r.status), ["abort", "pending"])
assert.deepEqual(aborted[2].requests.map(r => r.status), ["abort", "ok"])
assert.equal(aborted[2].text, "B")

const [history] = render(`import { useEffect } from "react"
export default function Steps({ path }) {
  useEffect(() => {
    function onBack() { alert(location.pathname) }
    addEventListener("popstate", onBack)
    return () => removeEventListener("popstate", onBack)
  }, [])
  return <output>{path}</output>
}`, {
  initial: { url: "/first" }, props: { path: { $location: "pathname" } },
  steps: [
    { op: "navigate", url: "/second" }, { op: "navigate", url: "/last", replace: true },
    { op: "back" }, { op: "forward" },
  ],
})
assert.deepEqual(history.map(f => f.text), ["/first", "/second", "/last", "/first", "/last"])
assert.deepEqual(history.map(f => f.alerts), [[], [], [], ["/first"], ["/first", "/last"]])

const click = { op: "click", selector: "#locate" }
const [granted, denied] = render(`import { useState } from "react"
export default function Locate() {
  const [result, setResult] = useState("ready")
  async function locate() {
    const p = await navigator.permissions.query({ name: "geolocation" })
    if (p.state === "denied") return setResult("denied")
    setResult("waiting")
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => setResult(String(coords.latitude)),
      () => setResult("unavailable"))
  }
  return <button id="locate" onClick={locate}>{result}</button>
}`,
  { initial: { permission: "granted", position: "pending" },
    steps: [click, { op: "position", value: { latitude: 15, longitude: 37 } }] },
  { initial: { permission: "denied", position: null }, steps: [click] },
)
assert.deepEqual(granted.map(f => f.text), ["ready", "waiting", "15"])
assert.deepEqual(granted[1].positions, [{ status: "pending", path: "/", state: "granted" }])
assert.deepEqual(granted[2].positions, [{ status: "ok", path: "/", state: "granted" }])
assert.deepEqual(denied[1].permissions, [{ name: "geolocation", state: "denied" }])
assert.deepEqual(denied[1].positions, [])
assert.equal(denied[1].text, "denied")

// A stopped run says what to correct: every unresolved import at once, every name a
// mock lacks, and the statement that threw. A bare code leaves the caller guessing.
function stop(source, { mocks, available, files = {}, steps = [] } = {}) {
  const entry = "screen.tsx"
  const input = { entry, reactVersion: "18.3.1", files: { [entry]: source, ...files }, mocks, available,
    cases: [{ args: [{ steps }] }] }
  const child = spawnSync(process.execPath, ["--no-warnings", worker], {
    input: JSON.stringify(input), encoding: "utf8", timeout: 15000,
  })
  assert.equal(child.status, 0, child.error?.message ?? child.stderr)
  assert.equal(child.stderr, "")
  const result = JSON.parse(child.stdout)
  assert(JSON.stringify(result).length < 6000)
  return result
}

const absent = stop(`import { format } from "./label"
import "pkg-two"
export default function Card() { return <p>{format("a")}</p> }`, {
  files: { "label.ts": `import { a, b } from "pkg-one"
import c, * as all from "pkg-two"
import type { Shape } from "types-only"
export const format = (x: string): Shape => a(x) + b(x) + c(x) + all.d(x)` },
})
assert.equal(absent.ok, false)
assert.equal(absent.error, "missing dependency")
assert.deepEqual(absent.detail, { missing: [
  { name: "pkg-one", names: ["a", "b"], files: ["label.ts"], more: 0 },
  { name: "pkg-two", names: ["default", "*"], files: ["label.ts", "screen.tsx"], more: 0 },
] })

const partial = stop(`import { a, b, c } from "lib"
export default function Card() { return <p>{a()}{b()}{c()}</p> }`, {
  mocks: { lib: { a: { kind: "return", value: "x" } } },
})
assert.equal(partial.error, "incomplete mock")
assert.deepEqual(partial.detail,
  { incomplete: [{ name: "lib", names: ["b", "c"], files: ["screen.tsx"], more: 0 }] })

// Both cases call the hook. Only an enabled button reads and applies the color.
const object = members => ({ kind: "object", members })
const colors = {
  default: object({ palette: object({ get: { kind: "return", when: "sky", value: "blue", otherwise: "gray" } }) }),
  useOptions: { kind: "factory", members: { apply: { kind: "identity" } } },
}
const pick = { op: "click", selector: "#pick" }
const [enabled, locked] = renderWithMocks({ colors }, `import theme, { useOptions } from "colors"
export default function Picker({ locked }) {
  const { apply } = useOptions()
  function pick() {
    if (!locked) alert(apply(theme.palette.get("sky"), "fallback"))
  }
  return <button id="pick" onClick={pick}>Pick</button>
}`, { steps: [pick] }, { props: { locked: true }, steps: [pick] })
const hookCall = { module: "colors", name: "useOptions" }
assert.deepEqual(enabled[0].calls, [hookCall])
assert.deepEqual(enabled[1].calls, [
  hookCall, { module: "colors", name: "default.palette.get" }, { module: "colors", name: "useOptions.apply" },
])
assert.deepEqual(enabled[1].alerts, ["blue"])
assert.deepEqual(locked[1].calls, [hookCall])
assert.deepEqual(locked[1].alerts, [])

// A value can look exactly like a definition, even inside a nested mock.
const data = object({ read: { kind: "identity" } })
const [literal] = renderWithMocks({ lib: { api: object({
  item: { kind: "value", value: data }, load: { kind: "return", value: data },
}) } }, `import { api } from "lib"
export default function Card() { return <p>{JSON.stringify([api.item, api.load()])}</p> }`, { steps: [] })
assert.deepEqual(JSON.parse(literal[0].text), [data, data])
assert.deepEqual(literal[0].calls, [{ module: "lib", name: "api.load" }])

// Check the whole definition before execution, including uncalled factories.
const checkMock = api => stop("export default function Card() { return <p>ok</p> }", { mocks: { lib: { api } } })
const depthFour = object({ a: object({ b: object({ c: object({ d: { kind: "identity" } }) }) }) })
assert.equal(checkMock(depthFour).ok, true)
for (const invalid of [
  object({ child: { kind: "unknown" } }),
  { kind: "factory", members: { child: null } },
  { kind: "factory", members: [] },
  object({ "a.b": { kind: "identity" } }),
  object({ constructor: { kind: "identity" } }),
  object({ extra: depthFour }),
]) {
  const result = checkMock(invalid)
  assert.equal(result.ok, false, JSON.stringify(invalid))
  assert.match(result.error, /mock/)
}

// The parent asks for the next files. It also learns which import of the entry pulls in the most.
const wide = stop(`import { one } from "./near"
import { two } from "./far"
export default function Card() { return <p>{one}{two}</p> }`, {
  files: { "far.ts": 'export { two } from "./deep"', "near.ts": "export const one = 1" },
  available: ["deep.ts"],
})
assert.deepEqual(wide.needed, ["deep.ts"])
assert.deepEqual(wide.fanout, [{ name: "./far", files: 2 }, { name: "./near", files: 1 }])

const broken = stop(`export default function Card() {
  const state: any = undefined
  return <p>{state.title}</p>
}`)
assert.equal(broken.ok, false)
assert.equal(broken.detail.thrown.name, "TypeError")
assert.deepEqual(broken.detail.thrown.at, { file: "screen.tsx", code: 'return React.createElement("p", null, state.title);' })

// An effect cleanup is the last thing to run. Name the call that failed there.
const cleanup = stop(`import { useEffect } from "react"
export default function Card() {
  useEffect(() => () => { (document.documentElement as any).release("lock") }, [])
  return <p>ready</p>
}`)
assert.match(cleanup.error, /^UI close failed/)
assert.equal(cleanup.detail.thrown.name, "TypeError")
assert.match(cleanup.detail.thrown.at.code, /release\("lock"\)/)

const lost = stop("export default function Card() { return <p>x</p> }",
  { steps: [{ op: "click", selector: "#absent" }] })
assert.equal(lost.error, "missing or invalid event target")
assert.equal(lost.detail.target.selector, "#absent")

// Product code sets an inline style and clears it again, usually in a cleanup.
const [styled] = render(`import { useEffect, useState } from "react"
export default function Card() {
  const [seen, setSeen] = useState("start")
  useEffect(() => {
    const style = document.documentElement.style
    style.setProperty("overflow-anchor", "none")
    const set = style.getPropertyValue("overflow-anchor")
    const old = style.removeProperty("overflow-anchor")
    setSeen([set, old, style.getPropertyValue("overflow-anchor"), style.removeProperty("absent")].join("|"))
    return () => { style.removeProperty("overflow-anchor") }
  }, [])
  return <p>{seen}</p>
}`, { steps: [] })
assert.equal(styled[0].text, "none|none||")

// Keep a reference across React commits. Text nodes and grandchildren never
// become entries, even when the first direct element changes.
const [children] = render(`import { useLayoutEffect, useRef } from "react"
export default function List({prepend=false, clear=false}) {
  const parent = useRef(null), saved = useRef(null)
  useLayoutEffect(() => {
    const box = parent.current
    const list = saved.current ??= box.children
    alert(JSON.stringify({
      same: list === box.children, collection: list instanceof HTMLCollection, firstNode: box.firstChild.nodeType,
      length: list.length, count: box.childElementCount, tags: [...list].map(x => x.tagName),
      first: box.firstElementChild?.tagName ?? null, last: box.lastElementChild?.tagName ?? null,
      indexed: list[0]?.tagName ?? null, item: list.item(0) === box.firstElementChild,
      outOfBounds: list.item(list.length), named: list.namedItem("tail") === box.lastElementChild,
    }))
  })
  return <div ref={parent}>start{prepend && <em>A</em>}{!clear && <span id="tail"><b>B</b></span>}end</div>
}`, { steps: [
  { op: "render", props: { prepend: true } },
  { op: "render", props: { clear: true } },
  { op: "render", props: {} },
] })
for (const [i, tags] of [["SPAN"], ["EM", "SPAN"], [], ["SPAN"]].entries()) {
  assert.deepEqual(JSON.parse(children.at(-1).alerts[i]), {
    same: true, collection: true, firstNode: 3, length: tags.length, count: tags.length, tags,
    first: tags[0] ?? null, last: tags.at(-1) ?? null, indexed: tags[0] ?? null,
    item: true, outOfBounds: null, named: true,
  })
}

console.log("OK")
