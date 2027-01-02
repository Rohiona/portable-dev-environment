"use strict"

const assert = require("node:assert/strict")
const {inspect} = require("../scripts/engine/parts/mock-boundary.cjs")

const target = "src/page.ts", test = "src/tests/view.test.ts"
const app = [
  'import Adapter from "transport"',
  'import {send} from "../helpers/log"',
  'import {label} from "./title"',
  'export async function show() {',
  '  let adapter = null',
  '  adapter = new Adapter()',
  '  await adapter.start()',
  '  send(true)',
  '  adapter.close()',
  '}',
  'export const heading = () => label()',
].join("\n")
const input = {target, test, files:{[target]:app}, ranges:{[target]:[[4,10]]}}
function audit(text, opts = {}) {
  const result = inspect({...input, text, ...opts})
  assert.deepEqual(result.gaps, [])
  return result.hazards
}

const spoof = audit(`
let live = false
jest.mock("transport", () => class {
  start(){live = true}
  close(){}
})
expect(live).toBe(false)`)
assert.equal(spoof[0].reason, "state")
assert.equal(spoof[0].module, "transport")
assert.ok(spoof[0].uses.some(s => s.operation === "new" && s.line === 6))
assert.ok(spoof[0].uses.some(s => s.member.endsWith(".close") && s.line === 9))
assert.equal(audit('jest.mock("transport", () => class {})')[0].reason, "instance")
assert.equal(audit('jest.mock("../page.ts", () => ({}))')[0].reason, "target")
assert.equal(audit('jest.mock("entry", () => ({}))', {aliases:{entry:target}})[0].reason, "target")
assert.equal(audit('const m = require("../page"); jest.spyOn(m, "show").mockReturnValue(true)')[0].reason, "target")
assert.deepEqual(audit('const m = require("../page"); jest.spyOn(m, "show")'), [])
assert.ok(inspect({...input,text:"jest.mock(selectModule())"}).gaps.length)
assert.ok(inspect({...input,text:"",aliases:{real:"src/__mocks__/device.ts"}}).gaps.length)
// The same dependency drives heading, but is unrelated to the failing show path.
const fixed = 'jest.mock("../title", () => ({label: () => "fixed"}))'
assert.deepEqual(audit(fixed), [])
assert.equal(audit(fixed,{ranges:{[target]:[[11,11]]}})[0].reason, "dependency")
assert.equal(audit(fixed,{ranges:null})[0].reason, "dependency")
assert.deepEqual(audit('jest.mock("../../helpers/log", () => ({ send: jest.fn() }))'), [])
assert.deepEqual(audit('jest.mock("./style.css", () => ({}))'), [])
assert.deepEqual(audit('jest.spyOn(navigator.mediaDevices, "enumerateDevices").mockResolvedValue([])'), [])
assert.deepEqual(audit("", {files:{[target]:"window.location.href = '/next'"}}), [])
assert.ok(audit("globalThis.decoder = () => 0").length)
const helper = "src/other.ts"
assert.equal(audit("", {files:{...input.files, [helper]:'jest.doMock("transport",()=>class {})'}})[0].reason,"instance")
assert.equal(audit('jest.mock("helpers",()=>({parse: x=>x}))', {
  files:{...input.files, [helper]:'import {parse} from "helpers"; export const convert = x=>parse(x)'},
  ranges:{[target]:[[4,10]],[helper]:[[1,1]]}})[0].reason, "return")
assert.deepEqual(audit('globalThis.fetch = jest.fn().mockResolvedValue({ok:false})'), [])
assert.ok(audit('let state; globalThis.fetch = () => state = true; expect(state).toBe(false)').length)
assert.ok(inspect({files:{"__mocks__/client.ts":"export const send = () => false"},
  target:"__mocks__/client.ts"}).gaps.length)
