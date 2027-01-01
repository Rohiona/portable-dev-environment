"use strict"

const assert = require("node:assert/strict")
const { probeFiles } = require("./observation-fixture.cjs")
const observe = require("../scripts/engine/parts/format-guard-observations.cjs")

function probe(text, lines = null, name = "widget.tsx", warnings) {
  const qs = probeFiles(observe, { [name]: text }, lines, warnings)
  for (const q of qs) {
    assert.equal(q.kind, "表示形式")
    assert.doesNotMatch(JSON.stringify(q), /DO_NOT_ECHO/)
  }
  return qs
}

const source = `import { useState as state } from "react"
function Panel(element: HTMLElement) {
  const [open, change] = state(false)
  const visible = () => {
    const match = /DO_NOT_ECHO/.exec(element.style.display)
    return match !== null
  }
  if (visible()) {
    change(true)
  }
  return open
}`
const results = probe(source, [5])
assert.equal(results.length, 1)
const [q] = results
assert.deepEqual(q.sites, [{ ref: "repo/src/widget.tsx:5" }])
for (const i of [6, 8, 9]) assert(q.peers.includes("repo/src/widget.tsx:" + i))
assert.match(q.ask, /一致しない/)
assert.equal(probe(source, [9]).length, 1)
assert.deepEqual(probe(source, [11]), [])
assert.deepEqual(probe(source, []), [])
assert.deepEqual(probe(source, null, "widget.spec.tsx"), [])
assert.deepEqual(probe(source.replace("visible())", "element.hidden)")), [])
assert.deepEqual(probe(source.replace("change(true)", "console.log(true)")), [])
assert.deepEqual(probe(source.replace("element.style.display", "userInput")), [])
assert.deepEqual(probe(source.replace("return match !== null", "return true")), [])
assert.deepEqual(probe(source.replace("if (visible())", "if ((() => false)())")), [])

const widget = (body) => `import * as View from "react"
function Widget(node) {
  const [, update] = View.useState(false)
  ${body}
}`
for (const body of [
  "if (/a/.test(node.style.width)) update(true)",
  "if (!node.className.match(/active/)) update(false)",
  "if (node.getAttribute('class')?.match(/done/)) update(true)",
  "if (/a/.exec(getComputedStyle(node).visibility) !== null) update(false)",
  "const pattern = /a/; const text = node.style.display; if (pattern.test(text)) update(true)",
  "function valid() { return /a/.test(node.style.opacity) }; valid() && update(true)",
  "const valid = () => /a/.test(node.style.opacity); valid() ? update(true) : update(false)",
  "const valid = /a/.test(node.style.opacity); if (valid) update(true); if (!valid) update(false)",
  "update(/a/.test(node.style.opacity))",
  "const valid = node.className.match(/done/); update(valid !== null)",
  "update(/a/.test(node.style.opacity) ? 'done' : 'idle')",
]) {
  assert.equal(probe(widget(body)).length, 1, body)
}
for (const body of [
  "if (/a/.test(value)) update(true)",
  "if (matcher.test(node.style.width)) update(true)",
  "if (/a/.test(node.name)) update(true)",
  "if (/a/.test(node.style.width)) console.log('fired')",
  "if (/a/.test(node.style.width)) { const update = log; update(true) }",
  "if (/a/.test(node.style.width)) { const later = () => update(true) }",
  "const old = /a/.test(node.style.width); { const old = true; if (old) update(true) }",
  "let valid = /a/.test(node.style.width); valid = false; if (valid) update(true)",
  "const done = () => done(); if (done()) update(true)",
  "function done() { /a/.test(node.style.width); return true }; if (done()) update(true)",
  "if (node.getAttribute('value').match(/a/)) update(true)",
  "const getComputedStyle = parse; if (/a/.test(getComputedStyle(node).color)) update(true)",
  "if (/a/.test(node.style.width)) { if (active) return false; }",
  "update(node.style.display.match(/a/))",
  "update(/a/.exec(node.style.display))",
  "const x = /a/.exec(node.style.width); if (another) update(x[0])",
]) {
  assert.deepEqual(probe(widget(body)), [], body)
}
assert.deepEqual(probe(source.replace('"react"', '"other"')), [])
assert.deepEqual(probe(source.replace('change(true)', 'const change = log; change(true)')), [])

const aliases = Array.from({ length: 40 }, (_, i) => `const v${i + 1} = v${i}`).join("\n")
const warnings = []
const long = widget(`const v0 = node.style.width; ${aliases}
  if (/a/.test(v40)) update(true)`)
assert.deepEqual(probe(long, null, "deep.tsx", warnings), [])
assert.equal(warnings.length, 1)
assert.match(warnings[0], /deep\.tsx.*上限/)
console.log("OK")
