"use strict"

const assert = require("node:assert/strict")
const { spawnSync } = require("node:child_process")
const path = require("node:path")
const { host } = require("../scripts/engine/ui-dom.cjs")

const photo = { name: "sample-01.jpg", type: "image/jpeg", size: 42, lastModified: 123 }
const choose = (...files) => ({ op: "files", selector: "input[type=file]", files })

// Check rejections on the host itself, independently of the scenario parser.
const ui = host()
try {
  const send = (op, data) => JSON.parse(ui.bridge(op, JSON.stringify(data)))
  const id = send("element", "input")
  send("insert", [3, id, null])
  const select = choose(photo)
  assert.throws(() => ui.dispatch({ ...select, selector: "input" }), /expected file input/)
  send("set", [id, "type", "file"])
  assert.throws(() => ui.dispatch({ op: "input", selector: "input", value: "x" }), /unsupported input/)
  assert.throws(() => ui.dispatch({ op: "click", selector: "input" }), /unsupported input/)
  assert.throws(() => ui.dispatch(select, "input"), /inactive target/)
  send("prop", [id, "disabled", true])
  assert.throws(() => ui.dispatch(select), /inactive target/)
  send("prop", [id, "disabled", false])
  assert.throws(() => ui.dispatch(choose(photo, photo)), /multiple files not allowed/)
  send("set", [id, "multiple", ""])
  for (const files of [null, photo, [], Array(9).fill(photo)]) {
    assert.throws(() => ui.dispatch({ ...select, files }), /invalid file selection/)
  }
  assert.throws(() => ui.dispatch({ ...select, path: "x" }), /invalid file selection/)
  for (const file of [
    null, "file", [], {}, { ...photo, path: "x" }, { ...photo, content: "x" },
    ...["", ".", "..", "../x", "a\\b", "C:x", "a\0b", "x\n", "\x7f", "\x85", "🍎".repeat(129)].map(name => ({ name })),
    ...[null, "a\n", "é", "a".repeat(101)].map(type => ({ ...photo, type })),
    ...["size", "lastModified"].flatMap(key => [null, -1, 0.5, true, "1", 2 ** 53].map(value => ({ ...photo, [key]: value }))),
  ]) assert.throws(() => ui.dispatch(choose(photo, file)), /invalid file metadata/)
  const limit = { name: "🍎".repeat(128), type: "x".repeat(100), size: Number.MAX_SAFE_INTEGER, lastModified: 0 }
  assert.deepEqual(ui.dispatch(choose(...Array(8).fill(limit))).files, Array(8).fill(limit))
  send("insert", [3, send("element", "input"), null])
  assert.throws(() => ui.dispatch({ ...select, selector: "input" }), /selector must match exactly once/)
} finally {
  ui.close()
}

// Drive React's delegated change handler, including the capture and bubble phases.
const entry = "picker.tsx"
const source = `import { useState, useRef, useLayoutEffect } from "react"
export default function Picker() {
  const [names, setNames] = useState("idle")
  const ref = useRef(null)
  useLayoutEffect(() => alert(ref.current.files.length), [])
  function changed(e) {
    const input = e.currentTarget, list = input.files
    if (e.target !== input || list !== input.files || !(list instanceof FileList) ||
        list.item(0) !== list[0] || list.item(list.length) !== null || !input.multiple) throw Error("invalid change")
    alert(JSON.stringify([e.type, input.value, [...list], typeof list[0].arrayBuffer, typeof list[0].path]))
    setNames(Array.from(list, f => f.name).join(","))
  }
  function clear() {
    ref.current.value = ""
    alert(JSON.stringify([ref.current.files.length, ref.current.value]))
  }
  return <section onChangeCapture={() => alert("capture")} onChange={() => alert("bubble")}>
    <input ref={ref} type="file" multiple onChange={changed} />
    <button onClick={clear}>Clear</button><p>{names}</p>
  </section>
}`
const steps = [choose(photo, { name: "b" }), { op: "click", selector: "button" }, choose(photo)]
const child = spawnSync(process.execPath, ["--no-warnings", path.resolve(__dirname, "../scripts/engine/ui-probe.cjs")], {
  input: JSON.stringify({ entry, reactVersion: "18.3.1", files: { [entry]: source }, cases: [{ args: [{ steps }] }] }),
  encoding: "utf8", timeout: 15000,
})
assert.equal(child.status, 0, child.error?.message ?? child.stderr)
assert.equal(child.stderr, "")
const result = JSON.parse(child.stdout)
assert.equal(result.ok, true, JSON.stringify(result))
const { frames } = result.results[0]
assert.deepEqual(frames.map(f => f.visible.at(-1)), ["idle", "sample-01.jpg,b", "sample-01.jpg,b", "sample-01.jpg"])
const changed = files => ["capture", JSON.stringify(["change", "C:\\fakepath\\sample-01.jpg", files, "undefined", "undefined"]), "bubble"]
assert.deepEqual(frames.at(-1).alerts, [
  "0", ...changed([photo, { name: "b", type: "", size: 0, lastModified: 0 }]), '[0,""]', ...changed([photo]),
])
console.log("OK synthetic file selections")
