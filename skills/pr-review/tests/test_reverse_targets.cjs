"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { scan } = require("../scripts/engine/impact/contract-facts.cjs")
const { locate } = require("../scripts/engine/impact/fixture-catalog.cjs")
const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-origin-"))
function put(file, body) {
  const f = path.join(root, "repo", file)
  fs.mkdirSync(path.dirname(f), {recursive:true})
  fs.writeFileSync(f, body)
}
try {
  put("main.ts", 'export const echo = (v: string) => v')
  put("other.ts", 'export const echo = (v: string) => v')
  put("index.ts", 'export {echo as read} from "./main"')
  put("changed.spec.ts", `import {read as lookup} from "./index"
import {echo as unused} from "./other"
const arg = "text"
it("reads", () => {
  const x = lookup(arg)
  expect(x).toBe(
    "text"
  )
})
it("other", () => expect(unused("y")).toBe("y"))
it.skip("skip", () => expect(lookup("skip")).toBe("skip"))
it("shadow", () => { const lookup = () => 1; expect(lookup()).toBe(1) })
it("unrelated", () => { lookup("x"); expect(1).toBe(1) })`)
  put("also.test.ts", 'import {echo} from "./main"; it("existing", () => expect(echo("a")).toBe("a"))')
  put("mock.test.ts", 'import {echo} from "./main"; jest.mock("./main"); it("mock", () => expect(echo("b")).toBe("b"))')
  const changed = (file, lines) => scan(context({root,files:[{path:file,repo:lines}]},"repo"))
  const fromTest = (lines) => changed("changed.spec.ts", lines)
  const test = fromTest([7])
  assert.deepEqual(test.symbols.map((f)=>f.site.file),["main.ts"])
  const sources = test.calls.filter(c=>c.seed)
  assert.deepEqual(sources.map(c=>c.site.line),[5])
  const item = test.assertions.find(a=>a.call===sources[0].id)
  assert.ok(item.changed && item.linked && !item.direct) // fixture input stays unresolved
  assert.deepEqual(test.assertions.filter(a=>a.direct).map(a=>a.expected),['"a"'])
  assert.deepEqual(fromTest([3]).calls.filter(c=>c.seed).map(c=>c.seed.kind),["input"])
  assert.equal(fromTest([12]).symbols.length,0)
  assert.equal(fromTest([13]).assertions.filter(a=>a.changed).length,0)
  assert.equal(fromTest([11]).assertions.find(a=>a.changed).linked,false)
  assert.equal(changed("mock.test.ts",[1]).assertions.find(a=>a.changed).linked,false)
  assert.equal(changed("main.ts",[1]).calls.some(c=>c.seed),false)

  const repo=path.join(root,"repo")
  put("tsconfig.json",'{"compilerOptions":{"paths":{"~/*":["./*"]}}}')
  put("locales/en/page.json",'{\n"section":{"text":"Expected"}\n}')
  put("locales/en/other.json",'{"section":{"text":"Wrong"}}')
  put("bad.json",'{"section":{"text":"First","text":"Second"}}')
  fs.writeFileSync(path.join(root,"outside.json"),'{"section":{"text":"Outside"}}')
  fs.symlinkSync(path.join(root,"outside.json"), path.join(repo,"link.json"))
  const catalogs=["~/locales/en/page.json","./bad.json","../outside.json","./link.json"]
    .map(from=>({from,site:{file:"main.ts"}}))
  const gaps=new Set()
  locate(repo,[{lookup:{key:"section.text",catalogs}}],gaps)
  assert.deepEqual(catalogs[0].resource,{file:"locales/en/page.json",line:2,value:"Expected"})
  assert.ok(catalogs.slice(1).every(c=>!c.resource))
  assert.ok(gaps.size>0)
} finally {
  fs.rmSync(root,{force:true,recursive:true})
}
