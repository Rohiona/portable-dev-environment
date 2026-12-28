"use strict"

const assert = require("node:assert/strict")
const { spawnSync } = require("node:child_process")
const path = require("node:path")
const worker = path.resolve(__dirname, "../scripts/engine/ui-probe.cjs")

function render(source, ...scenarios) {
  const entry = "screen.tsx"
  const input = { entry, reactVersion:"18.3.1", files: { [entry]: source }, cases: scenarios.map(scene => ({ args: [scene] })) }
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

console.log("OK")
