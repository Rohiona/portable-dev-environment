"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { load } = require("../scripts/engine/ast-try/lib.cjs")
const observe = require("../scripts/engine/parts/http-observations.cjs")

function probe(text, lines = true, file = "read.ts", warnings = []) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "http-case-"))
  const previous = process.env.DIRS
  try {
    process.env.DIRS = "src"
    fs.mkdirSync(path.join(dir, "src"))
    fs.writeFileSync(path.join(dir, "src", file), text)
    const diff = ["===== src/" + file]
    text.split("\n").forEach((line, i) => {
      const added = lines === true || lines.includes(i + 1)
      diff.push(String(i + 1).padStart(4) + (added ? " + " : "   ") + line)
    })
    const questions = observe(load(dir), diff.join("\n"), { warnings })
    for (const q of questions) {
      assert.equal(q.kind, "HTTP応答")
      assert(q.title && q.fact && q.ask && q.sites.length)
      assert(!("focus" in q))
      assert.doesNotMatch(JSON.stringify(q), /DO_NOT_ECHO|privateAlias/)
      const refs = q.sites.map((s) => s.ref).concat(q.peers)
      assert.equal(new Set(refs).size, refs.length)
      for (const ref of refs) assert(q.fact.includes(ref), ref)
    }
    return questions
  } finally {
    if (previous === undefined) delete process.env.DIRS
    else process.env.DIRS = previous
    fs.rmSync(dir, { recursive: true, force: true })
  }
}

const code = `async function read() {
  const r = await fetch(
    "/DO_NOT_ECHO"
  )
  const privateAlias = (r)
  return await privateAlias.json()
}`
const q = probe(code, [3])
assert.equal(q.length, 1)
assert.deepEqual(q[0].sites, [{ ref: "repo/src/read.ts:3" }])
assert.deepEqual(q[0].peers, ["repo/src/read.ts:5", "repo/src/read.ts:6"])
assert.match(q[0].fact, /json\(\).*ok.*status/)
assert.match(q[0].ask, /4xx.*5xx/)
assert.deepEqual(probe(code, [6])[0].peers, ["repo/src/read.ts:2", "repo/src/read.ts:5"])
assert.deepEqual(probe(code, [1, 5]), [])
assert.deepEqual(probe(code, []), [])
assert.deepEqual(probe(code, true, "read.spec.ts"), [])

const run = (body) => probe("async function read() { const r = await fetch(url); " + body + " }")
for (const method of ["text", "blob", "formData", "arrayBuffer", "bytes"]) {
  const [result] = run("const a = r; const b = a; return b." + method + "()")
  assert(result.fact.includes(method + "()"))
}
for (const before of [
  "console.log(r.status)",
  "if (data.status >= 400) throw failure",
  "const other = await fetch(next); if (!other.ok) return",
  "if (!r.ok) { console.warn(r.status) }",
  "if (flag) { if (!r.ok) return }",
  "function later() { if (!r.ok) throw failure }",
  "{ const r = other; if (!r.ok) return }",
]) {
  const results = run(before + "; return r.json()")
  assert.equal(results.length, 1, before)
  assert.match(results[0].fact, /直接の分岐/, before)
}
assert.equal(run("const data = await r.json(); if (!r.ok) return; return data").length, 1)
const caught = `async function f() {
  try { const r = await globalThis.fetch(url); return await r.text() }
  catch { return null }
}`
assert.equal(probe(caught).length, 1)
assert.equal(probe("async function f() { const r = await fetch(url), a = r; return a.text() }").length, 1)
for (const before of [
  "verify(r)",
  "ensureValid(r.status)",
  "const valid = r.ok; if (!valid) throw failure",
  "const { status } = r; if (status >= 400) return",
]) {
  const [indirect] = run(before + "; return r.json()")
  assert.match(indirect.fact, /不明/, before)
  assert.doesNotMatch(indirect.fact, /直接の分岐/, before)
}

for (const body of [
  "if (!(r.ok)) { log(); throw failure } return r.json()",
  "const other = r; if (other.status >= 400) return; return r.text()",
  "if (r.ok) return r.json(); else return r.text()",
  "if (r.ok) { log() } else { return } return r.json()",
  "if (r.status >= 200 && r.status < 300) { return r.json() }",
  "return r.ok ? r.json() : null",
  "return r.ok && r.json()",
  "switch (r.status) { case 200: return r.json() }",
  "return () => r.json()",
  "function inner(r) { return r.json() }",
  "return other.json()",
  "return passThrough(r)",
  "return; r.json()",
]) assert.deepEqual(run(body), [], body)

for (const example of [
  code.replace("read()", "read(fetch)"),
  code.replace("fetch(", "client.fetch("),
  code.replace("read()", "read(window)").replace("fetch(", "window.fetch("),
  'import { fetch } from "./missing"\n' + code,
  code.replace("const r", "let r"),
  code.replace("await fetch", "fetch"),
]) assert.deepEqual(probe(example), [], example)
const warnings = []
probe(code.replace("const privateAlias", "step();".repeat(800) + " const privateAlias"), true, "read.ts", warnings)
assert.equal(warnings.length, 1)
assert.match(warnings[0], /read\.ts.*上限/)
console.log("OK")
