"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const ts = require("typescript")
const { context, walk } = require("../scripts/engine/impact/context.cjs")
const { create } = require("../scripts/engine/impact/test-module.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "dynamic-module-"))
const repo = path.join(root, "repo")
const cases = `export {}
const load = async (key) => {
  if (key === undefined) { delete store.field } else { store.field = key }; jest.resetModules()
  return import("./a")
}
describe("suite", () => {
  let api: typeof import("./a")
  beforeEach(async () => { api = await load(key) })
  it("uses setup", () => api.read("ok hook"))
  const eager = api.read
  it("captures before setup", () => eager("bad eager"))
  describe("nested", () => {
    it("inherits setup", () => api.read("ok inner"))
    it("shadows setup", () => { const api = fake; api.read("bad shadow") })
  })
})
it("local", async () => {
  const {read: f} = await load(key)
  f("ok renamed")
  const api = await import("./a")
  api["size"]("ok member")
  const alias = api.read
  alias("ok alias")
  const {get} = await import("./index")
  get("ok reexport")
  const {read} = await import("./index")
  read("bad type reexport")
  const {read: second} = await import("./b")
  second("ok other")
  const {read: erased} = await import("./missing") as typeof import("./a")
  erased("bad missing")
  const wrong = fake as typeof import("./a")
  wrong.read("bad type assertion")
  const {read: fallback = other} = await load(key)
  fallback("bad default")
  const {read: promise} = load(key)
  promise("bad missing await")
  const {read: variable} = await import(key)
  variable("bad variable")
  const {read: external} = await import("package")
  external("bad external")
  const {read: unrelated} = await import("./other.test")
  unrelated("bad test source")
  const mixed = async () => { if (key) return import("./a"); return import("./b") }
  const {read: choice} = await mixed()
  choice("bad conditional")
  let change = () => import("./a")
  const {read: mutable} = await change()
  mutable("bad mutable helper")
  const replaced = await load(key)
  replaced.read = other
  replaced.read("bad member write")
})
let shared: typeof import("./a")
describe("left", () => {
  beforeAll(async () => { shared = await import("./a") })
  it("own", () => shared.read("ok direct"))
})
describe("right", () => {
  it("sibling", () => shared.read("bad sibling"))
})
`

const invalid = [
  "",
  "const beforeEach = () => {}; beforeEach(async () => { item = await load(key) })",
  "afterEach(async () => { item = await load(key) })",
  "if (key) return; beforeEach(async () => { item = await load(key) })",
  "beforeEach(async () => { if (key) item = await load(key) })",
  "beforeEach(async () => { if (key) return; item = await load(key) })",
  "beforeEach(async () => { item = await load(key); item = other })",
  "beforeEach(async () => { item = await load(key); ({item} = other) })",
  "beforeEach(async () => { item = await load(key) }); beforeAll(async () => { item = await import('./b') })",
  "it('other', async () => { item = await load(key) })",
  "beforeEach(async () => { const load = () => other; item = await load(key) })",
]
const code = cases + invalid.map((pre, i) =>
  `describe("negative", () => {
    let item: typeof import("./a")
    ${pre}
    it("unresolved", () => item.read("bad ${i}"))
  })`).join("\n")

try {
  fs.mkdirSync(repo)
  const fn = "export function read(v) { return v }"
  fs.writeFileSync(path.join(repo, "a.ts"), fn + "\nexport const size = (v) => v.length")
  fs.writeFileSync(path.join(repo, "b.ts"), fn)
  fs.writeFileSync(path.join(repo, "index.ts"), 'export { read as get } from "./a"; export type { read } from "./a"')
  fs.writeFileSync(path.join(repo, "other.test.ts"), fn)
  fs.writeFileSync(path.join(repo, "case.test.ts"), code)
  const ctx = context({ root, files: [] }, "repo")
  const source = (file) => ctx.program.getSourceFile(path.join(repo, file))
  const test = source("case.test.ts")
  assert.equal(test.parseDiagnostics.length, 0)
  const [read, size] = source("a.ts").statements
  const resolve = create(ctx, (ctx, n) => ts.isIdentifier(n) && !ctx.declaration(n) ? n.text : undefined)
  const seen = new Map()
  walk(test, (n) => {
    if (!ts.isCallExpression(n) || !n.arguments.length || !ts.isStringLiteralLike(n.arguments[0])) return
    const label = n.arguments[0].text
    if (!/^(ok|bad) /.test(label)) return
    const hit = resolve(n.expression)
    seen.set(label, hit)
    if (label.startsWith("bad")) return assert.equal(hit?.fn?.getText(), undefined, label)
    const expected = label === "ok other" ? source("b.ts").statements[0] :
      label === "ok member" ? size.declarationList.declarations[0].initializer : read
    assert.equal(hit?.fn === expected, true, label)
    assert.equal(hit.via.at(-1).kind, "import")
  })
  assert.equal(seen.size, 22 + invalid.length)
  assert.deepEqual(seen.get("ok hook").via, [
    { file:"case.test.ts", line:8, end:8, start:code.indexOf("api = await"), kind:"assignment" },
    { file:"case.test.ts", line:2, end:5, start:code.indexOf("async (key)"), kind:"helper" },
    { file:"case.test.ts", line:4, end:4, start:code.indexOf("import("), kind:"import" },
  ])
  assert.deepEqual(seen.get("ok renamed").via.map((s) => s.kind), ["binding", "helper", "import"])
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive:true, force:true })
}
