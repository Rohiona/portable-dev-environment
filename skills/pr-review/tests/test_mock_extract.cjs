"use strict"

const assert = require("node:assert/strict")
const {extract} = require("../scripts/engine/parts/mock-extract.cjs")

function mocks(text, path) {
  const out = extract(text, path)
  assert.deepEqual(out.gaps, [])
  return out.mocks
}

// The assertion observes mutable state invented inside a replacement. It would
// still fail if the actual dependency already handled this sequence correctly.
const [device] = mocks([
  "let running = false, finish",
  "jest.mock('device', () => class {",
  "  begin() { return new Promise(resolve => { finish = () => { running = true; resolve() } }) }",
  "  end() { running = false }",
  "}, {virtual:true})",
  "async function check() { await runSystem(); return running }",
  "test('sample', async () => expect(await check()).toBe(false))",
].join("\n"))
assert.deepEqual(device, {module: "device", kind: "mock", line: 2, behavior: "logic", derived: true})

// Recorded arguments are observations of the caller. They are not new behavior.
const captures = mocks([
  "let clicked, inserted",
  "jest.mock('a', () => () => ({ save: x => inserted = x }))",
  "jest.mock('b', () => p => { clicked = p.onClick; return {} })",
  "jest.mock('c', () => ({ write: jest.fn() }))",
  "expect(inserted).toEqual(expected)",
].join("\n"))
assert.deepEqual(captures.map(x => x.behavior), ["observer", "observer", "observer"])
assert.ok(captures.every(x => !x.derived))

const fixtures = mocks([
  "jest.mock('styles', () => ({}))",
  "jest.mock('id', () => ({ id: () => 'constant' }))",
  "jest.mock('locale', () => ({ format: x => language + x }))",
  "jest.mock('simple', () => ({ forward: x => x, ignore() {}, empty: () => null }))",
  "jest.mock('nested', () => ({ value: x => x.value }))",
  "jest.mock('empty', () => () => undefined)",
  "jest.mock('changed', () => ({ wrap: x => ({ value: x }) }))",
  "jest.mock('unknown')",
].join("\n"))
assert.deepEqual(fixtures.map(x => x.behavior),
  ["inert", "input", "logic", "input", "input", "input", "input", "logic"])
assert.deepEqual(fixtures.filter(x => x.passthrough).map(x => x.module), ["simple", "empty"])

// Resolve bindings rather than matching token strings or comments.
const renamed = mocks([
  "import {jest as J} from '@jest/globals'",
  "import * as dep from 'base'",
  "const {doMock: stub} = J",
  "const set = J['setMock']",
  "stub('./env', () => ({ok:true}))",
  "set('plugin', {run:()=>false})",
  "const spy = J.spyOn(dep, 'enabled')",
  "spy.mockReturnValueOnce(false)",
  "J.replaceProperty(dep, 'title', 'fake')",
].join("\n"))
assert.deepEqual(renamed.map(x => [x.module, x.kind, x.member, x.line]), [
  ["./env", "doMock", undefined, 5],
  ["plugin", "setMock", undefined, 6],
  ["base", "spyOn", "enabled", 7],
  ["base", "mockReturnValueOnce", "enabled", 8],
  ["base", "replaceProperty", "title", 9],
])
assert.ok(renamed[2].passthrough && !renamed[3].passthrough)
const chain = mocks("jest.spyOn(require('lib').default, 'save').mockImplementation(() => false)")
assert.equal(chain.length, 2)
assert.ok(chain.every(x => x.module === "lib" && x.member === "default.save"))
assert.ok(chain.some(x => !x.passthrough && x.kind === "mockImplementation"))
assert.deepEqual(mocks("const { jest: j } = require('@jest/globals'); j.mock('data', () => ({}))",
  "lib/a.test.js").map(x => x.module), ["data"])

const assignments = mocks([
  "import service from './service'",
  "const dep = require('backend')",
  "dep.get = () => false",
  "service.run = () => true",
  "jest.mocked(dep.get).mockResolvedValueOnce('ok')",
  "Object.defineProperty(navigator,'mediaDevices',{value:{getDevices:()=>[]}})",
  "window.fetch = jest.fn()",
  "Object.assign(dep, {a:1})",
].join("\n"))
assert.deepEqual(assignments.map(x => [x.module, x.member, x.kind]), [
  ["backend", "get", "assign"],
  ["./service", "default.run", "assign"],
  ["backend", "get", "mockResolvedValueOnce"],
  ["@global", "navigator.mediaDevices", "defineProperty"],
  ["@global", "window.fetch", "assign"],
  ["backend", undefined, "assign"],
])

assert.deepEqual(mocks([
  "// jest.mock('not-called')",
  "const example = 'jest.mock(\"string\")'",
  "function own(jest: any) { jest.mock('not-jest') }",
  "const spy = jest.fn()",
  "spy.mockReturnValue(1)",
  "const local = {}; local.x = 4",
  "const root = <div>hello</div>",
].join("\n")), [])
for (const invalid of ["jest.mock(getName())", "jest.spyOn(obj, 'x')", "jest.enableAutomock()",
    "jest[method]('m')", "require('x')[key] = () => true", "jest.mock('x', ( => {} )"]) {
  assert.ok(extract(invalid).gaps.length, invalid)
}

const related = mocks([
  "const state = { active: false }",
  "jest.mock('external', () => ({ open() { state.active = true } }))",
  "expect(state.active).toBe(false)",
  "jest.mock('fixed', () => ({ get: jest.fn(() => true) }))",
  "jest.mock('mixed', () => ({ get: () => true, write: jest.fn() }))",
  "jest.requireActual('backend').send = () => false",
].join("\n"))
assert.ok(related[0].derived)
assert.deepEqual(related.map(x => x.behavior), ["logic", "input", "logic", "input"])
assert.equal(related[3].module, "backend")
