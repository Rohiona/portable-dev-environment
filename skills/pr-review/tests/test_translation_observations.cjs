"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const observe = require("../scripts/engine/parts/translation-observations.cjs")
const root = fs.mkdtempSync(path.join(os.tmpdir(), "locale-check-"))
const repo = path.join(root, "repo"), before = path.join(root, "before")
function put(dir, file, obj) {
  const name = path.join(dir, file)
  fs.mkdirSync(path.dirname(name), { recursive: true })
  fs.writeFileSync(name, typeof obj === "string" ? obj : JSON.stringify(obj, null, 2))
}
const a = "locales/fr/nav.json", b = "locales/de/nav.json"
const check = (...paths) => observe(repo, before, paths.map(f => "===== " + f).join("\n"))
const source = { one: { save: "Sauver" }, two: { save: "Sauver" } }
const target = { one: { save: "Speichern" }, two: { save: "Sichern" } }
try {
  put(before, a, { one: source.one })
  put(before, b, { one: target.one })
  put(repo, a, source)
  put(repo, b, target)
  const { questions, warnings } = check(a, b)
  assert.deepEqual(warnings, [])
  assert.equal(questions.length, 1)
  const [q] = questions
  assert.equal(q.kind, "訳語")
  assert.match(q.fact, /Sauver.*Speichern.*Sichern/)
  assert.deepEqual(q.sites, [{ ref: "repo/" + a + ":6" }, { ref: "repo/" + b + ":6" }])
  assert.deepEqual(q.peers, ["repo/" + a + ":3", "repo/" + b + ":3"])
  assert.equal(check(a).questions.length, 0)
  for (const replacement of [
    { one: target.one, two: target.one },
    { one: target.one, two: { save: " SPEICHERN " } },
    { one: target.one, two: { other: "Sichern" } },
    { one: target.one, two: { save: "" } },
  ]) {
    put(repo, b, replacement)
    assert.deepEqual(check(a, b).questions, [])
  }
  put(repo, b, target)
  put(repo, a, { one: source.one, two: { save: "Garder" } })
  assert.deepEqual(check(a, b).questions, [])
  put(repo, a, source)
  put(before, a, source)
  put(before, b, target)
  assert.deepEqual(check(a, b).questions, [])
  put(repo, b, '{"save":"x","save":"y"}')
  assert.equal(check(a, b).warnings.length, 1)
  put(repo, "text/fr.json", source)
  put(repo, "text/de.json", target)
  assert.equal(check("text/fr.json", "text/de.json").questions.length, 1)
  put(root, "other/nav.json", target)
  fs.symlinkSync(path.join(root, "other"), path.join(repo, "locales/it"))
  assert.deepEqual(check(a, "locales/it/nav.json").questions, [])
  assert.deepEqual(check("../locales/fr/nav.json", "../locales/de/nav.json").questions, [])
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive:true, force:true })
}
