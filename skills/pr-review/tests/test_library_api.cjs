"use strict"
const assert = require("node:assert/strict")
const { discover, inspect } = require("../scripts/engine/parts/library-api.cjs")

const declaration = {
  entry: "types/index.d.ts",
  files: {
    "types/index.d.ts": 'export { decode } from "./reader.js";export * from "./model.js";',
    "types/reader.d.ts": `
      import type { Settings } from "./model.js"
      export declare function decode(value:string, options?: Settings): Promise<import("./model.js").Display[]>
    `,
    "types/model.d.ts": `
      interface Fields {
        /** Printed using {@link Settings.region | region}. */
        label:string
        height:number
      }
      export interface Display extends Omit<Fields, "height"> { width: number }
      export interface Settings {
        /** @defaultValue "regional" */
        region?:string
        unrelated?:number
      }
    `
  }
}
const legacy = {
  entry: "index.d.ts", files: {
    "index.d.ts": `
    export enum Switches {
      Active,
      /** Special rules apply when parsing Route 42 (mode extended). */
      Extended,
      /** Different handling for Route 43. */
      Different,
    }
    export enum Choices { ROUTE_42 }
  `}
}
function test(text, options={}) {
  const sources=[
    {side:"before",scope:"one",file:"a.ts",text:options.older||
      'import { Switches as Mode, Choices } from "older";const active=Mode.Active; const choice=Choices.ROUTE_42;'},
    {side:"repo",scope:options.scope||"one",file:"b.ts",text},
  ]
  const {uses,gaps}=discover(sources)
  assert.deepEqual(gaps,[])
  return inspect({sources,uses:uses.map(u=>({...u,pkg:u.index})),packages:[legacy,declaration]})
}
const src=`
  import {decode as read} from "next/sub"
  const settings={unrelated: 0}
  const routes={use: "Route42"}
  async function show(){
    const [first]=await read("id",{...settings})
    const {label: answer}=first
    return answer
  }`
const [a,b] = test(src)
assert.equal(a.notes.length,1)
assert.equal(a.notes[0].name,"Extended")
assert.equal(b.links.length,1)
const link=b.links[0]
assert.equal(link.status,"omitted")
assert.equal(link.api,"decode")
assert.equal(link.option,"region")
assert.equal(link.default,'"regional"')
assert.match(link.field,/model\.d\.ts:\d+$/)
assert.match(link.signature,/reader\.d\.ts:\d+$/)
assert.equal(test(src.replace('{...settings}','{...settings,region:"x"}'))[1].links[0].status,"specified")
assert.equal(test(src.replace('{...settings}','{...fromElsewhere}'))[1].links[0].status,"unknown")
assert.equal(test(src.replace('async function','settings.region="y"; async function'))[1].links[0].status,"unknown")
assert.deepEqual(test(src.replace('label: answer','width: answer'))[1].links,[])
assert.deepEqual(test(src.replace('}=first','}=other'))[1].links,[])
assert.deepEqual(test(src,{scope:"different"})[0].notes,[])
assert.deepEqual(test(src.replace('Route42','Another'))[0].notes,[])
const modified=src.replace('const [first]=await read("id",{...settings})','const first=(await read("id"))[0]')
assert.equal(test(modified)[1].links[0].status,"omitted")
assert.equal(test(src.replace("async function", "customise(settings); async function"))[1].links[0].status, "unknown")
const wrong = {entry:"index.d.ts", files:{"index.d.ts":"export interface {"}}
const broken = inspect({sources:[{side:"repo", scope:".",file:"src/x.ts",text:src}],
  uses:[{index:0, spec:"next/sub",at:2,pkg:0}], packages:[wrong]})
assert.equal(broken[0].gaps.length, 1)
assert.equal(broken[0].links.length, 0)
const scan=discover([{file:"x.ts",text:'import type { K } from "type-only"; import { k } from "./x"; import("other"); import(name);'}])
assert.equal(scan.gaps.length,1)
assert.deepEqual(scan.uses.map(x=>[x.spec,x.dynamic]),[['other',true]])
console.log("OK library return values, option status, aliases, fallback, shape and scope")
