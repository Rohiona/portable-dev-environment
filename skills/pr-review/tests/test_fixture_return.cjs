"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const ts = require("typescript")
const { context, walk } = require("../scripts/engine/impact/context.cjs")
const { trace } = require("../scripts/engine/impact/fixture-return.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "fixture-return-"))
const source = `export const choose = (target: any, fields: any, names: any) => {
  if (!target) return undefined
  if (target.kind === "text") {
    return names.text
  }
  if (target.kind !== "other") return fields.text
  else return names["fallback"]
}
export const direct = (input: any) => input.text
export function change(input: any) { input.text = "new"; return input.text }
export function shared(input: any, edit: boolean) {
  if (edit) input.text = "new"
  return input.text
}
export function dynamic(input: any) { return input[key] }
export function hidden(input: any) { if (unknown()) return "bad"; return input.text }
export function shadow(input: any) { if (true) { const input = other; return input.text } }
export async function later(input: any) { return input.text }`

const cases = `import { choose as select, direct, change, shared, dynamic, hidden, shadow, later } from "./source"
const labels = {
  text: "a\\x20b", fallback: 'other',
  format: (x) => x, bad() { throw Error() }
} as const
const alias = labels
const tag = {kind: "text"}
const f = select
test("branches", () => {
  expect(f(tag, fields, alias)).toBe('a b')
  expect(select({kind: "other"}, fields, labels)).toBe("other")
  expect(select({kind: "third"}, {text: "third"}, labels)).toBe("third")
  expect(select({kind: unknown()}, fields, labels)).toBe('a b')
  expect(select(null, fields, labels)).toBe('a b')
  expect(select(tag, fields, labels)).toBe("other")
  expect(select(other, fields, labels)).toBe('a b')
})
test("same spelling", () => {
  const labels = {text: 'different'}
  expect(select(tag, fields, labels)).toBe('a b')
  const direct = () => "x"
  expect(direct({text:"x"})).toBe("x")
})
`

const negative = [
  'let a = {text:"x"}',
  'const a = {text:"x"}; a.text = "new"',
  'const a = {text:"x"}; const b = a; delete b["text"]',
  'const a = {text:"x"}; const b = a; b.text++',
  'const a = {text:"x"}; Object.assign(a, other)',
  'const a = {text:"x"}; (a.text as any)++',
  'const a = {text:"x"}; ({text: a.text} = other)',
  'const a = {text:"x"}; const b = a; const c = b; c.text = "y"',
  'const a = {text:"x", text:"y"}',
  'const a = {text:"x", ...other}',
  'const a = {text:"x", [key]: 1}',
  'const a = {text:"x", __proto__: null}',
  'const a = {get text() { return "x" }}',
  'const a = {text: unknown()}',
  'const a = {text:"x"}; alter(a)',
  'const a = {text:"x"}; const wrapper = {a}',
  'const a = {text:"x"}; const b = a; b.text = "y"',
  'const a = {text:"x"}; let b = a; b.text = "y"',
]
const code = cases + negative.map((pre, i) =>
  `test("${i}", () => { ${pre}; expect(direct(a)).toBe("x") })`).join("\n") + `
expect(direct({text:"x"})).toBe(wanted)
expect(direct(...args)).toBe("x")
expect(direct?.({text:"x"})).toBe("x")
test("another call can mutate the fixture", () => {
  const a = {text:"x"}
  shared(a, true)
  expect(shared(a, false)).toBe("x")
})
expect(change({text:"x"})).toBe("x")
expect(dynamic({text:"x"})).toBe("x")
expect(hidden({text:"x"})).toBe("x")
expect(shadow({text:"x"})).toBe("x")
expect(later({text:"x"})).toBe("x")
expect(direct({text:""})).toBe("")
`

try {
  const repo = path.join(root, "repo")
  fs.mkdirSync(repo)
  fs.writeFileSync(path.join(repo, "source.ts"), source)
  fs.writeFileSync(path.join(repo, "case.test.ts"), code)
  const ctx = context({ root, files: [] }, "repo")
  const fns = new Map(), results = []
  for (const s of ctx.program.getSourceFile(path.join(repo, "source.ts")).statements) {
    const d = ts.isVariableStatement(s) ? s.declarationList.declarations[0] : s
    fns.set(d.name.text, d.initializer || d)
  }
  const tests = ctx.program.getSourceFile(path.join(repo, "case.test.ts"))
  assert.equal(tests.parseDiagnostics.length, 0)
  walk(tests, (n) => {
    if (!ts.isCallExpression(n) || n.expression.name?.text !== "toBe") return
    const call = n.expression.expression.arguments[0]
    const fn = fns.get(call.expression.text) || fns.get("choose")
    results.push(trace(ctx, fn, call, n.arguments[0]))
  })
  const at = (line, token) => ({ file: "source.ts", start: source.indexOf(token), line, end: line })
  assert.deepEqual(results[0], {
    index: 2, field: "text", parameter: "names", value: "a b",
    source: { file: "case.test.ts", start: code.indexOf('"a\\x20b"'), line: 3, end: 3 },
    returned: at(4, "return names.text"),
    conditions: [
      { site: at(2, "!target"), text: "!target → false" },
      { site: at(3, 'target.kind === "text"'), text: 'target.kind === "text" → true' },
    ],
  })
  assert.equal(results[1].field, "fallback")
  assert.equal(results[2].index, 1)
  assert.equal(results.length, 19 + negative.length)
  for (const [i, result] of results.entries())
    if (i >= 3 && i < results.length - 1) assert.equal(result, null, "case " + i)
  assert.equal(results.at(-1).value, "")
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
