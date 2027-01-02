"use strict"

const fs = require("node:fs")
const path = require("node:path")
const os = require("node:os")
const assert = require("node:assert/strict")
const { index } = require("../scripts/engine/whole/syntax.cjs")
const { collect } = require("../scripts/engine/whole/library-calls.cjs")
const { makeResolver } = require("../scripts/engine/whole/resolve.cjs")

// The compiler sees no installed packages. Aliased imports from two absent
// modules must still retain separate bindings, including in nested closures.
const files = {
  "module.ts": [
    'import Device from "driver"',
    'import {Device as Other} from "extra"',
    'function run() {',
    '  let client: Device | null = null',
    '  async function connect() {',
    '    if (!await Device.supported()) return',
    '    client = new Device()',
    '    await client.open()',
    '  }',
    '  return () => { client?.stop(); client = null }',
    '}',
    'function shadow(client: Other) { client.close() }',
    'function unrelated() { const client = new Other(); client.close() }',
  ],
  "nested.ts": [
    'import {Box as Service, encode as send} from "@scope/tools/adapter"',
    'import * as ops from "ops"',
    'import * as disk from "node:fs"',
    'import {go} from "inner"',
    'import type {Invalid} from "types"',
    'const alias = Service',
    'const box = new alias()',
    'const other = box',
    'other["reset"]()',
    'send(5); ops.sum(1,2); disk.readFile("x"); go(); new Invalid()',
    'ops.Device.enabled(); new ops.Device().end()',
    'const x = new Service(); x[key]()',
    'ops.sum(2, 1)\u2028;ops.sum(1, 2)',
  ],
  "inner.ts": ['export function go() {}'],
  "dynamic.cjs": [
    'const {read: load} = require("data")',
    'load()',
    'function f(require) { require("shadow").load() }',
    'const Build = require("build")',
    'const obj = new Build()',
    'obj.run()',
    'const top = require("top"); top.send("x")',
    'const spare = require("inner"); spare.go()',
    'const lib = require(name); lib.execute()',
  ],
  "cleanup.ts": [
    'import Socket from "network"',
    'const ref = getContainer()',
    'const inner = new Socket()',
    'ref.current = inner',
    'function cancel() { ref.current?.shutdown(); ref.current = null }',
    'function other(ref) { ref.current?.shutdown() }',
  ],
  "unknown.ts": [
    'import Client from "client"',
    'let c = new Client(); c = untracked(); c.run()',
    'function shadow(Client) { new Client().run() }',
  ],
  "ignored.test.ts": ['import x from "testkit"; x()'],
  "tests/helper.ts": ['import z from "helper"; z()'],
  "same.ts": ['import {work} from "same"; work()'],
  "caller.ts": [
    'import {push as forward, route, other} from "./helper"',
    'const send = forward',
    'export function submit(value:string) {',
    '  return send(',
    '    value,',
    '  )',
    '}',
    'const choose = flag ? forward : other; choose("z")',
    'forward("x"); forward("y")',
    'route("b")',
    'function shadow(forward) { forward("c") }',
    'other("quiet")',
  ],
  "helper.ts": [
    'import Channel from "lib-transport"',
    'import {send, detached, nested, later} from "lib-helper"',
    'import {forward} from "./more"',
    'export function push(value:string){',
    '  const channel = new Channel()',
    '  send(value)',
    '  setTimeout(() => nested())',
    '  return channel.write(value)',
    '}',
    'export function other(value:string){ return detached(value) }',
    'export function route(value:string){return forward(value)}',
    'export function teardown(){ later() }',
  ],
  "more.ts": ['import {remote} from "deep"; export function forward(x:string){return remote(x)}'],
  "wide.ts": ['import {proceed} from "external"', ...Array(513).fill("proceed()")],
  "load.ts": [
    'async function apply() {',
    '  const {parse: convert} = await import("parser")',
    '  return convert(2)',
    '}',
  ],
}
const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-library-calls-"))
try {
  const tree = {}, changes = new Map()
  for (const [file, lines] of Object.entries(files)) {
    const output = path.join(root, "repo", file)
    fs.mkdirSync(path.dirname(output), {recursive:true})
    fs.writeFileSync(output, lines.join("\n"))
    changes.set(file, lines.map((_, i) => i + 1))
    tree[file] = "x"
  }
  changes.set("module.ts", [8])
  changes.set("cleanup.ts", [5])
  changes.set("same.ts", [])
  changes.set("wide.ts", [])
  const graph = index({root, tree, changes}, "repo", {node(){}, edge(){}})
  const result = collect(graph, changes)
  assert.deepEqual(collect(graph, changes), result)
  const rows = file => result.uses.filter(u => u.file === file)
  const summary = file => rows(file).map(u => [u.line, u.spec, u.exported, u.kind, u.member])
  assert.deepEqual(summary("module.ts"), [
    [6, "driver", "default", "static", "supported"],
    [7, "driver", "default", "new", "constructor"],
    [8, "driver", "default", "instance", "open"],
    [10, "driver", "default", "instance", "stop"],
  ])
  assert.ok(rows("module.ts").every(u => u.near === 8 && u.changed === (u.line === 8)))
  assert.deepEqual(summary("nested.ts"), [
    [7,"@scope/tools/adapter","Box","new","constructor"],
    [9,"@scope/tools/adapter","Box","instance","reset"],
    [10,"@scope/tools/adapter","encode","call",""],
    [10,"ops","sum","call",""],
    [11,"ops","Device","static","enabled"],
    [11,"ops","Device","new","constructor"],
    [11,"ops","Device","instance","end"],
    [12,"@scope/tools/adapter","Box","new","constructor"],
    [13,"ops","sum","call",""],
    [13,"ops","sum","call",""],
  ])
  assert.deepEqual(summary("dynamic.cjs"), [
    [2,"data","read","call",""],
    [5,"build","default","new","constructor"],
    [6,"build","default","instance","run"],
    [7,"top","send","call",""],
  ])
  assert.ok(rows("dynamic.cjs").every(u=>u.commonjs))
  assert.ok(rows("nested.ts").every(u=>!u.commonjs))
  assert.deepEqual(summary("load.ts"), [[3,"parser","parse","call",""]])
  assert.deepEqual(summary("unknown.ts"), [[2,"client","default","new","constructor"]])
  assert.deepEqual(summary("cleanup.ts"), [
    [3,"network","default","new","constructor"],
    [5,"network","default","instance","shutdown"],
  ])
  for (const file of ["ignored.test.ts","same.ts","tests/helper.ts"]) assert.deepEqual(rows(file), [])
  assert.ok(result.gaps.some(m=>m.includes("動的")))
  assert.ok(result.gaps.some(m=>m.includes("メンバー")))
  assert.ok(result.gaps.some(m=>m.includes("生成元")))
  for (const row of result.uses) {
    const text = files[row.file].join("\n")
    assert.equal(text.slice(0,row.start).split("\n").length, row.line)
    assert.ok(row.stop > row.start && row.stop <= text.length)
    assert.ok(changes.get(row.file).includes(row.near))
  }
  const resolved = {...graph, resolve: makeResolver(graph.ctx, graph.files)}
  const selected = new Map([["caller.ts", [5, 8, 9, 10, 11]]])
  assert.deepEqual(collect(graph, selected).uses, [])  // No resolver, no second-hand guesses.
  const indirect = collect(resolved, selected)
  assert.equal(indirect.uses.length, 9)
  assert.deepEqual([...new Set(indirect.uses.map(u => u.line))], [5, 6, 8])
  assert.ok(indirect.uses.every(u => u.file === "helper.ts" && !u.changed && u.via.file === "caller.ts"))
  assert.ok(indirect.uses.every(u => u.via.line === 4 ? u.near === 5 : u.via.line === 9 && u.near === 9))
  assert.equal(new Set(indirect.uses.map(u => u.via.start)).size, 3)  // Same line, distinct calls.
  for (const u of indirect.uses) {
    const original = files[u.via.file].join("\n").slice(u.via.start, u.via.stop)
    assert.match(original, /^(?:send|forward)\(/)
  }
  const mixed = collect(resolved, new Map([...selected, ["helper.ts", [10]]]))
  assert.equal(mixed.uses.filter(u => !u.via).length, 1)
  assert.equal(mixed.uses.filter(u => u.via).length, 9)
  const direct = collect(resolved, new Map([...selected, ["helper.ts", [6]]]))
  assert.equal(direct.uses.length, 3)
  assert.ok(direct.uses.every(u => !u.via && u.near === 6))
  const crowded = collect(resolved, new Map([...selected, ["wide.ts", [1]]]))
  assert.equal(crowded.uses.length, 512)
  assert.ok(crowded.uses.every(u => !u.via))
  assert.ok(crowded.gaps.some(m => m.includes("10件は未確認")))
  const many = collect(graph, new Map([["wide.ts", [1]]]))
  assert.equal(many.uses.length, 512)
  assert.ok(many.uses.every(u => u.near === 1 && !u.changed))
  assert.ok(many.gaps.some(m => m.includes("1件は未確認")))
} finally {
  fs.rmSync(root, {recursive:true, force:true})
}
