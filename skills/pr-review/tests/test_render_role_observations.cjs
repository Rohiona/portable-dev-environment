"use strict"
const assert = require("node:assert/strict")
const { ts } = require("../scripts/engine/ast-try/lib.cjs")
const { probeFiles } = require("./observation-fixture.cjs")
const observe = require("../scripts/engine/parts/render-role-observations.cjs")

const prior = `export function AudioPlayer({ type }) {
  return <div><audio /></div>
}`
const now = `export function AudioPlayer({ type }) {
  if (type) return <div><video title="DO_NOT_ECHO" /></div>
  return <div><audio /></div>
}
const first = <AudioPlayer type />
function Other(AudioPlayer) { return <AudioPlayer /> }`
function probe(current, old, edits = [2], extra = {}) {
  const files = { "panel.tsx": current, ...extra }
  function before(file) {
    if (old && file === "src/panel.tsx")
      return ts.createSourceFile(file, old, ts.ScriptTarget.Latest, true)
  }
  return probeFiles((L, diff, opts) => observe(L, diff, { ...opts, before }), files, { "panel.tsx": edits })
}

const q = probe(now, prior, [2], {
  "alias.tsx": 'import {AudioPlayer as Widget} from "./panel"\nconst secondary = <Widget />',
  "namespace.tsx": 'import * as UI from "./panel"\nconst third = <UI.AudioPlayer />',
  "other.tsx": 'import {AudioPlayer} from "./other-directory"\nconst unrelated = <AudioPlayer />',
  "panel.test.tsx": 'import {AudioPlayer} from "./panel"\nconst test = <AudioPlayer />',
})
assert.equal(q.length, 1)
assert.equal(q[0].kind, "描画の責務")
assert.match(q[0].fact, /audio.*video/)
assert.doesNotMatch(JSON.stringify(q), /DO_NOT_ECHO/)
assert.match(q[0].ask, /名前/)
assert.match(q[0].ask, /分岐/)
assert.deepEqual(q[0].sites, [{ref:"repo/src/panel.tsx:2"}])
assert.deepEqual(q[0].peers.sort(), [
  "repo/src/alias.tsx:2", "repo/src/namespace.tsx:2", "repo/src/panel.tsx:1", "repo/src/panel.tsx:3", "repo/src/panel.tsx:5",
])
assert.deepEqual(probe(now, prior, [3]), [])
assert.deepEqual(probe(now, undefined), [])
assert.deepEqual(probe(now, now), [])
assert.deepEqual(probe(now, prior + "\n" + prior), [])
assert.deepEqual(probe(now, prior.replace("Player", "Controller")), [])
assert.deepEqual(probe(now.replaceAll("AudioPlayer", "MediaPlayer"), prior.replaceAll("AudioPlayer", "MediaPlayer")), [])
assert.deepEqual(probe(now.replaceAll("AudioPlayer", "AudioOnlyVideoPlayer"), prior.replaceAll("AudioPlayer", "AudioOnlyVideoPlayer")), [])

const component = expr => `export const ButtonField = props =>
  ${expr}`
const normal = component("<button />")
assert.equal(probe(component("props.flag ? <button /> : <select />"), normal).length, 1)
for (const expression of [
  "<button><img /></button>",
  "<div><button /><img /></div>",
  "props.flag ? <button /> : null",
  "props.flag ? <button /> : <span>loading</span>",
  "<select />",
  "items.map(x => x ? <select/> : <button/>)",
]) assert.deepEqual(probe(component(expression), normal), [], expression)
assert.deepEqual(probe(prior.replace("  return", "  const nested = () => <video />\n  return"), prior), [])
const wrapped = component("<><div>{props.flag ? <button /> : <select />}</div></>")
assert.equal(probe(wrapped, normal).length, 1)
assert.deepEqual(probe(wrapped, normal + " broken syntax"), [])
assert.deepEqual(probe(wrapped, normal.replace("ButtonField", "Field")), [])
const acronym = src => src.replaceAll("AudioPlayer", "AUDIOPlayer")
assert.equal(probe(acronym(now), acronym(prior)).length, 1)
assert.deepEqual(probe(now.replaceAll("AudioPlayer", "Audiophile"), prior.replace("AudioPlayer", "Audiophile")), [])
assert.deepEqual(probe(now.replaceAll("AudioPlayer", "AudioPlayer2Video"), prior.replace("AudioPlayer", "AudioPlayer2Video")), [])
assert.deepEqual(probe(now.replace('video title=', 'audio title='), prior), [])
console.log("OK")
