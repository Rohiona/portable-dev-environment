"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { scan } = require("../scripts/engine/impact/assertions.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-assertions-"))
function put(file, code) {
  fs.mkdirSync(path.join(root, "repo", path.dirname(file)), { recursive: true })
  fs.writeFileSync(path.join(root, "repo", file), code)
}

try {
  put("src/a.ts", `export function read(s: string) { return s || null }
export const count = (s: string) => s.length
export default function Label() { return null }`)
  put("src/index.ts", 'export { read as get, count } from "./a"')
  put("src/b.ts", "export function read(s: string) { return s }")
  put("case.test.ts", `import { describe as group, test as check, expect as see } from "vitest"
import { get as lookup } from "@/index"
import * as api from "@/index"
import { read } from "@/b"
const alias = lookup
group("queries", () => {
  check("literal", () => {
    see(alias("a b")).toBe("a b")
    const actual = lookup("")
    see(actual).toBeNull()
    see(api.count("aa")).toEqual(2)
    see(read("other")).toBe("other")
  })
  check("unrelated", () => { lookup("alone"); see(1).toBe(1) })
  check("negative", () => see(lookup("negative")).not.toBeNull())
  check("unknown", () => {
    see(lookup(input)).toBe("x")
    see(lookup("x")).toEqual(dynamic())
    see(lookup("y")).toBeTruthy()
    see(lookup("z").length).toBe(1)
    see(lookup?.("optional")).toBeNull()
  })
  check("branch", () => {
    if (flag) see(lookup("first")).toBe("first")
    if (!flag) return
    see(lookup("later")).toBe("later")
  })
  check("callback", () => { const never = () => see(lookup("no")).toBe("no") })
  check.each([])("table", () => see(lookup("table")).toBe("table"))
  check("mutated", () => { const a = lookup("x"); change(a); see(a).toBe("x") })
  check("variable", () => { let a = lookup("x"); a = "b"; see(a).toBe("b") })
  check("undefined", () => see(lookup(undefined)).toBeUndefined())
  check("literal object", () => see(lookup({ key: [false, -1] })).toStrictEqual(["a"]))
  check("spread", () => see(lookup({ ...x })).toStrictEqual(["x"]))
  check.skip("skipped", () => see(lookup("skip")).toBeNull())
  check.todo("todo", () => see(lookup("todo")).toBeNull())
  group.skip("suite", () => check("nested", () => see(lookup("suite")).toBeNull()))
  check("shadow", () => { const lookup = () => "local"; see(lookup()).toBe("local") })
  check("shadow expect", () => { const see = () => null; see(lookup("shadow")).toBeNull() })
})`)
  put("focus.spec.js", `import { read } from "./src/a"
test("not selected", () => expect(read("first")).toBe("first"))
describe.only("focus", () => it("selected", () => expect(read("second")).toBe("second")))`)
  put("__tests__/mock.ts", `import { vi as mocker } from "vitest"
import { read } from "../src/a"
test("mocked", () => expect(read("mock")).toBe("mock"))
mocker.mock("../src/a")`)
  put("spy.test.ts", `import * as lib from "./src/a"
import { jest as j } from "@jest/globals"
it("spied", () => { j.spyOn(lib, "read"); expect(lib.read("spy")).toBe("spy") })`)
  put("shadow.test.ts", `import { read } from "./src/a"
const jest = { mock: () => {} }
jest.mock("./src/a")
it("shadow jest", () => expect(read("real")).toBe("real"))`)
  put("fake.test.ts", `import { read } from "./src/a"
import { test } from "./fake"
test("fake", () => expect(read("fake")).toBe("fake"))`)
  put("type.test.ts", `import type { read } from "./src/a"
test("type only", () => expect(read("type")).toBe("type"))`)
  put("label.test.tsx", `import Title from "./src/a"
import { render as mount, screen } from "@testing-library/react"
it("render", () => { mount(<Title size={2} />); expect(screen.getByText("2")).toBeDefined() })`)
  put("invalid.test.ts", 'it("invalid", => {')
  put("other.ts", 'import { read } from "./src/a"; test("helper", () => expect(read("h")).toBe("h"))')
  const ctx = context({ root, files: [] }, "repo")
  const [read, count, label] = ctx.program.getSourceFile(path.join(root, "repo/src/a.ts")).statements
  const arrow = count.declarationList.declarations[0].initializer
  const data = scan(ctx, [read, arrow, label])
  assert.deepEqual(JSON.parse(JSON.stringify(data)), data)
  const { tests, calls, assertions, limitations } = data
  const test = (title) => tests.find((t) => t.title === title)
  const used = (title) => calls.filter((c) => c.test === test(title).id)
  const checked = (title) => assertions.filter((a) => used(title).some((c) => c.id === a.call))
  const direct = assertions.filter((a) => a.direct)
  assert.deepEqual(direct.map((a) => a.expected).sort(), ['"a b"', '"real"', '"second"', "2", '["a"]', "null", "undefined"])
  assert.deepEqual(checked("literal").map((a) => a.matcher), ["toBe", "toBeNull", "toEqual"])
  assert.deepEqual(used("literal").map((c) => c.inputs), [['"a b"'], ['""'], ['"aa"']])
  assert.deepEqual(used("literal").map((c) => c.target), [read, read, arrow].map((d) => "src/a.ts@" + d.getStart()))
  const call = used("literal")[0]
  assert.deepEqual(call.site, { file: "case.test.ts", line: 8, end: 8, start: fs.readFileSync(
    path.join(root, "repo/case.test.ts"), "utf8").indexOf('alias("a b")') })
  assert.equal(checked("negative")[0].negated, true)
  assert.equal(checked("unknown").length, 4)
  assert.equal(checked("branch").length, 2)
  assert.equal(checked("callback").length, 1)
  assert.equal(used("render")[0].kind, "render")
  assert.equal(used("render")[0].target, "src/a.ts@" + label.getStart())
  for (const name of ["unrelated", "variable", "shadow expect", "render"]) {
    assert.equal(used(name).length, 1)
    assert.equal(checked(name).length, 0)
  }
  for (const name of ["mocked", "spied", "todo", "skipped", "nested", "not selected"]) {
    assert.equal(checked(name)[0].direct, false)
    assert.equal(test(name).skipped, !["mocked", "spied"].includes(name))
  }
  for (const name of ["table", "mutated", "spread"]) assert.equal(checked(name)[0].direct, false)
  for (const name of ["fake", "shadow", "helper", "type only"]) assert.equal(test(name), undefined)
  assert.equal(limitations.length, 2)
  for (const rows of [tests, calls, assertions]) assert.equal(new Set(rows.map((r) => r.id)).size, rows.length)
  assert.deepEqual(scan(ctx, []), { tests: [], calls: [], assertions: [], limitations: [] })
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
