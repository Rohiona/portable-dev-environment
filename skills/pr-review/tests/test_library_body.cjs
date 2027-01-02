"use strict"

const assert = require("node:assert/strict")
const {slice} = require("../scripts/engine/parts/library-body.cjs")
const pkg = (text, extra={}) => ({entry:"index.js", files:{"index.js":text,...extra}})
const api = (exported, member="", kind="call") => ({exported,member,kind,line:1})
const instance = member => api("default",member,"instance")
const names = out => out.blocks.map(x=>x.member)
const bodies = out => out.blocks.map(x=>x.text).join("\n")

// Only the called export and its helper. A same-named sibling on the wrong
// side of a re-export never contributes, and no JavaScript here is executed.
const chain = pkg('export {run as convert} from "./b.js"; throw Error("must not run")', {
  "a.js":'export const run = () => "other"',
  "b.js":'function adjust(x) {return x+1}\nexport const run = x => adjust(x)',
})
const selected = slice(chain,[api("convert"),api("convert")])
assert.deepEqual(selected.gaps,[])
assert.deepEqual(names(selected),["convert","adjust"])
assert.deepEqual(selected.blocks.map(x=>[x.path,x.lo,x.hi,x.via,x.sourceMap]),[
  ["b.js",2,2,"",false], ["b.js",1,1,"convert",false],
])
assert.doesNotMatch(bodies(selected),/other|must not run/)
assert.deepEqual(names(slice(pkg('module.exports = require("./api")',{
  "api.js":'exports.send = function(n) {return n+1}',
}),[api("send")])),["send"])
assert.deepEqual(names(slice(pkg('function read(v){return v} module.exports={read}'),[api("read")])),["read"])
assert.deepEqual(names(slice(pkg('module.exports = x => x'),[api("default")])),["default"])
assert.deepEqual(names(slice(pkg('module.exports = class {f(){return 4}}'),[instance("f")])),["f"])

// A single emitted line can contain several independent methods.
const compact = pkg('export default class A {static get(){return "static"} get(){return "instance"}}')
assert.equal(bodies(slice(compact,[instance("get")])), 'get(){return "instance"}')
assert.equal(bodies(slice(compact,[api("default","get","static")])), 'static get(){return "static"}')

// Preserve the condition after an await, the matching flag write through
// another method, and the guarded helper in spite of unrelated setup code.
const padding = Array.from({length:50},(_,i)=>"    this.buffer"+i+" = "+i).join("\n")
const original = `class Job {
  private done = false
  constructor(n:number);
  constructor(n:number) {
${padding}
  }
  async run() {
${padding}
    const token = await receive()
    if (this.done) {
      Job.discard(token)
      return
    }
    commit(token)
  }
  abort() {this.mark()}
  private mark() {
    this.done = true
${padding}
  }
  private static discard(token: unknown) {
    release(token)
  }
}
export default Job`
const mapped = {...pkg('export default class J {}'),
  mapping:{"index.js":{source:"src/main.ts", text:original}}}
const events = [api("default","constructor","new"),instance("run"),instance("abort")]
const view = slice(mapped,events)
assert.deepEqual(view,slice(mapped,events))
assert.match(bodies(view),/await receive\(\)\s+if \(this.done\) \{\s+Job.discard\(token\)\s+return/)
assert.match(bodies(view),/this.done = true/)
assert.match(view.blocks.find(b=>b.via==="run" && b.member==="discard").text,/release\(token\)/)
assert.ok(view.gaps.length && view.blocks.length <= 12)
assert.ok(view.blocks.reduce((n,b)=>n+b.text.length,0) <= 2800)
for (const b of view.blocks) {
  assert.equal(b.path,"src/main.ts")
  assert.ok(b.sourceMap)
  assert.ok(b.text.length<=580 && b.text.length>0)
  assert.ok(original.split("\n").slice(b.lo-1,b.hi).join("\n").includes(b.text))
  assert.equal(b.text.split("\n").length,b.hi-b.lo+1)
}

const cycle = pkg('export function first(){second()} function second(){first()}')
assert.deepEqual(names(slice(cycle,[api("first")])),["first","second"])
for (const target of [
  pkg('export const unused = 2'),
  pkg('export function run() {'),
  pkg('export function run(){} export function run(){}'),
  pkg('export {run} from "../internal.js"', {"internal.js":"export function run(){}"}),
  pkg('module.exports = require("./index")'),
  pkg('export {run} from "./absent.js"'),
  pkg('module.exports = flag ? require("./one") : require("./two")',
    {"one.js": "exports.run = x => x", "two.js":"exports.run = x => 2*x"}),
]) {
  const report = slice(target,[api("run")])
  assert.deepEqual(report.blocks,[])
  assert.ok(report.gaps.length)
}

// A runtime build switch cannot be decided by the reviewing machine.
const switched = pkg(`"use strict";
if (process.env.MODE === "fast") {module.exports = require("./a")}
else {module.exports = require("./b")}`, {
  "a.js":"exports.send = x => x+1",
  "b.js":"exports.send = x => x-1"
})
const options = slice(switched,[api("send")])
assert.deepEqual(options.blocks.map(b=>b.condition),['process.env.MODE === "fast"', '!(process.env.MODE === "fast")'])
assert.match(bodies(options),/x\+1/)
assert.match(bodies(options),/x-1/)
assert.ok(options.gaps.length)
delete switched.files["b.js"]
assert.deepEqual(slice(switched,[api("send")]).blocks,[])
