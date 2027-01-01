"use strict"

const assert = require("node:assert/strict")
const path = require("node:path")
const { spawnSync } = require("node:child_process")
const engine = path.resolve(__dirname, "../scripts/engine/compare-functions.cjs")
const left = { file: "src/a.ts", from: 1, to: 1, name: "alpha" }
const right = { file: "src/b.ts", from: 1, to: 1, name: "beta" }
const base = {
  left, right, cases: [{ args: [2] }],
  files: { [left.file]: "function alpha(x:number){return x}", [right.file]: "const beta = x => x + 1" },
}
let checked = 0

function invoke(input) {
  const p = spawnSync(process.execPath, ["--no-warnings", "--max-old-space-size=256", engine], {
    input: JSON.stringify(input), encoding: "utf8", timeout: 8000,
    env: { SYNTHETIC_MARKER: "guest-must-not-see-this" },
  })
  assert.equal(p.status, 0, p.error?.message ?? p.stderr)
  assert.equal(p.stderr, "")
  assert(!p.stdout.includes("guest-must-not-see-this"))
  checked++
  return JSON.parse(p.stdout)
}

function reject(code, options = {}) {
  const r = invoke({ ...base, files: { ...base.files, [left.file]: code }, ...options })
  assert.equal(r.ok, false, JSON.stringify(r).slice(0, 100))
  assert.deepEqual(Object.keys(r).filter((k) => k !== "detail").sort(), ["error", "ok"])
  assert(JSON.stringify(r.detail ?? null).length < 4000)
  assert(r.error && r.error.length < 80)
}

const observed = invoke({
  left: { ...left, from: 5, to: 8 }, right: { ...right, file: left.file, from: 9, to: 9 },
  cases: [{ args: [null] }, { args: [0] }, { args: [2] }],
  files: { [left.file]: `import { unused } from "external"
const unrelated = unused()
throw Error("not a module probe")
const factor = 4
async function alpha(x: number|null) {
  if (x == null) return undefined
  console.log(x); return await Promise.resolve(x * factor)
}
const beta = function(x) { return x === null ? null : x * 3 }` },
})
assert.equal(observed.ok, true, observed.error)
assert.equal(observed.runtime, "quickjs-wasm")
const sample = { value: null, args: [2], calls: [], logs: [], loaded: [left.file] }
assert.deepEqual(observed.left, [
  { ...sample, args: [null], returnedVoid: true },
  { ...sample, args: [0], value: 0, logs: [{ level: "log", text: "0" }] },
  { ...sample, value: 8, logs: [{ level: "log", text: "2" }] },
])
assert.deepEqual(observed.right, [{ ...sample, args: [null] }, { ...sample, args: [0], value: 0 }, { ...sample, value: 6 }])

const mutation = invoke({
  ...base, cases: [{ args: [{ n: 1 }, []] }, { args: [{ n: 1 }, []] }],
  files: {
    [left.file]: "async function alpha(row, items){await 1; items.push(++row.n)}",
    [right.file]: "function beta(row, items){}",
  },
})
assert.equal(mutation.ok, true, mutation.error)
for (const r of mutation.left) assert.deepEqual(r.args, [{ n: 2 }, [2]])
for (const r of mutation.right) assert.deepEqual(r.args, [{ n: 1 }, []])

const project = {
  ...base, left: { ...left, from: 2, to: 2 }, right: { ...right, file: "other/b.ts", from: 2, to: 2 },
  available: ["src/lib/index.ts", "src/defs.ts", "other/tsconfig.json", "other/base.json", "other/defs.ts"],
  files: {
    [left.file]: `import { step as next, unrelated } from "./lib"
export function alpha(x:number){return next(x)}`,
    "other/b.ts": `import next from "@/defs"
export const beta = (x:number) => next(x)`,
  },
}
assert.deepEqual(invoke(project), { ok: true, needed: ["src/lib/index.ts", "other/tsconfig.json"] })
project.configs = { "other/tsconfig.json": '{"extends":"./base"}' }
project.files["src/lib/index.ts"] = `export { step } from "../defs.js"
export { unrelated } from "unavailable"`
assert.deepEqual(invoke(project), { ok: true, needed: ["src/defs.ts", "other/base.json"] })
project.configs["other/base.json"] = '{"compilerOptions":{"paths":{"@/*":["./*"]}}}'
project.files["src/defs.ts"] = `import { extra } from "external"
const unused = extra()
const offset = 3, unrelated = extra()
const plus = (x:number) => x + offset
export { plus as step }`
assert.deepEqual(invoke(project), { ok: true, needed: ["other/defs.ts"] })
project.files["other/defs.ts"] = "function step(x:number){return x + 4}; export default step"
const result = invoke(project)
assert.equal(result.ok, true, result.error)
assert.deepEqual(result.left, [{ ...sample, value: 5, loaded: [left.file, "src/lib/index.ts", "src/defs.ts"] }])
assert.deepEqual(result.right, [{ ...sample, value: 6, loaded: ["other/b.ts", "other/defs.ts"] }])

const lexical = invoke({
  ...base, files: {
    [left.file]: "import { x } from 'unused'; const y=1; function alpha(x){return {x,y}}",
    [right.file]: "function beta(x){return {x,y:1}}",
  },
})
assert.equal(lexical.ok, true, lexical.error)
assert.deepEqual(lexical.left[0].value, { x: 2, y: 1 })
assert.deepEqual(lexical.right[0].value, { x: 2, y: 1 })

for (const code of [
  "function other(){return 1}",
  "function alpha(){\nreturn 1\n}",
  "class A { alpha(){return 1} }",
  "function outer(){ function alpha(){return 1} }",
  "let alpha = () => 1",
  "await using alpha = () => 1",
  "declare const step=1; function alpha(){return step}",
  "function alpha(){}; alpha=()=>2",
  "function alpha(){}; function alpha(){}",
  "let count=0; function alpha(){ return ++count }",
  "const state={x:1};state.x=2;function alpha(){return state.x}",
  "const state={x:1};Object.assign(state,{x:2});function alpha(){return state.x}",
  "const state=[];state.push(1);function alpha(){return state.length}",
  "function alpha(){return this.x}",
  "const a=init();function alpha(){return a}",
  "function alpha(){return absent}",
  "import { readFile } from 'node:fs';function alpha(){return readFile('file')}",
  "function alpha(){return process.env.SYNTHETIC_MARKER}",
  "function alpha(){return import('./other')}",
  "function alpha(){return eval('1')}",
  "function alpha(){return require('fs')}",
  "function alpha(){return new Promise(()=>{})}",
  "function alpha(){return NaN}",
  "function alpha(){throw Error('guest-must-not-see-this')}",
  "function alpha(){while(true){}}",
]) reject(code)
reject("function alpha(x){x.bad=undefined}", { cases: [{ args: [{}] }] })
for (const options of [
  { right: left },
  { left: { ...left, from: 2 } },
  { left: { ...left, name: "alpha; console.log(1)" } },
  { right: { ...right, name: "unknown" } },
  { cases: [] },
  { cases: [{ args: [], source: "doSomething()" }] },
  { mocks: { example: { step: { return: 1 } } } },
]) reject(base.files[left.file], options)
console.log("OK", checked, "isolated function comparisons")
