"use strict"

const assert = require("node:assert/strict")
const { probeFiles } = require("./observation-fixture.cjs")
const observe = require("../scripts/engine/parts/input-path-observations.cjs")

function run(code, edits, name = "widget.tsx") {
  const qs = probeFiles(observe, { [name]: code }, edits)
  assert.doesNotMatch(JSON.stringify(qs), /NEVER_ECHO/)
  return qs
}

const fill = `function assign(raw, index) {
  const box = document.querySelector<HTMLInputElement>(
    \`[data-id="NEVER_ECHO-\${index}"]\`
  )
  if (box) {
    box.value = raw
  }
}`
const [pick] = run(fill, [3])
assert.equal(pick.kind, "書込先の要素")
assert.deepEqual(pick.sites, [{ ref: "repo/src/widget.tsx:3" }])
assert(pick.peers.includes("repo/src/widget.tsx:6"))
assert.match(pick.ask, /input/)
assert.equal(run(fill,[6]).length, 1)
assert.equal(run(fill.replace("HTMLInputElement","HTMLSelectElement")).length, 1)
assert.equal(run(fill.replace("HTMLInputElement","HTMLTextAreaElement")).length, 1)
assert.equal(run(fill.replace("box.value", "const alias = box; alias.value")).length, 1)
for (const code of [
  fill.replace("[data-id", "input[data-id"),
  fill.replace("querySelector<", "querySelectorAll<"),
  fill.replace("box.value = raw", "return box.value"),
  fill.replace("box.value", "const box = other; box.value"),
  fill.replace("if (box)", "if (box instanceof HTMLInputElement)"),
  fill.replace("if (box)", "if (box?.matches('input'))"),
  fill.replace("box.value", "other.value"),
  fill.replace("document.querySelector", "store.querySelector"),
  fill.replace("assign(raw, index)", "assign(raw, index, document)"),
  fill.replace("HTMLInputElement","HTMLElement"),
]) assert.deepEqual(run(code), [], code)
assert.deepEqual(run(fill, [1]), [])
assert.deepEqual(run(fill, undefined, "widget.test.tsx"), [])

const form = `import { useState as remember, useEffect } from "react"
import { check } from "./rules"
function Field({ lookup, rules, show }) {
  const [current, put] = remember("")
  const store = e => {
    const v = e.target.value
    if (rules) put(v)
  }
  const finish = e => {
    const typed = e.currentTarget.value
    const problem = check({ typed }, rules)
    show(problem)
  }
  useEffect(() => {
    const normalized = current.trim()
    if (!/^NEVER_ECHO$/.test(normalized)) return
    lookup(normalized)
  }, [current])
  return <input onBlur={finish} onChange={store}/>
}`
const [validation] = run(form, [16])
assert.equal(validation.kind, "入力検証")
assert.deepEqual(validation.sites, [{ref:"repo/src/widget.tsx:16"}])
assert(validation.peers.includes("repo/src/widget.tsx:11"))
assert.match(validation.ask, /check/)
assert.equal(run(form.replace("current.trim()", "current")).length, 1)
assert.equal(run(form.replace("<input", "<textarea")).length, 1)
assert.equal(run(form.replace("current.trim()", 'current.replace(/-/g, "")')).length, 1)
for (const other of [
  form.replace("put(v)", "put(other)"),
  form.replace("remember(\"\")", "other(\"\")"),
  form.replace("lookup(normalized)", "lookup(other)"),
  form.replace("current.trim()", "other.trim()"),
  form.replace("if (!/", "if (check(current, rules)) return; if (!/"),
  form.replace("if (!/", "if (unrelated) return; if (!/").replace(".test(normalized)",".test(other)"),
  form.replace("show(problem)", "show()"),
  form.replace("check({ typed }", "check({ other }"),
  form.replace("onBlur={finish}", "onBlur={other}"),
  form.replace("[current])", "[other])"),
  form.replace("onChange={store}", "/><input onChange={store}"),
  form.replace("if (!/", "const current = external; if (!/").replace("normalized = current.trim()","normalized = other"),
]) assert.deepEqual(run(other), [], other)
assert.deepEqual(run(form, [3]), [])
