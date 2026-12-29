"use strict"

// Synthetic TypeScript held entirely in memory.
const assert = require("node:assert/strict")
const ts = require("typescript")
const { createInputTracer } = require("../scripts/engine/parts/slice-inputs.cjs")

function fixture(rows, other = {}) {
  const files = new Map(
    Object.entries({ "entry.tsx": rows, ...other }).map(([file, lines]) => [
      "/src/" + file,
      lines.join("\n"),
    ]),
  )
  const program = ts.createProgram(
    [...files.keys()],
    {
      noLib: true,
      types: [],
      jsx: ts.JsxEmit.Preserve,
      module: ts.ModuleKind.ESNext,
      moduleResolution: ts.ModuleResolutionKind.Bundler,
    },
    {
      getSourceFile: (file, version) =>
        files.has(file) ? ts.createSourceFile(file, files.get(file), version, true) : undefined,
      readFile: (file) => files.get(file),
      fileExists: (file) => files.has(file),
      getDefaultLibFileName: () => "/lib.d.ts",
      getCurrentDirectory: () => "/src",
      getCanonicalFileName: (file) => file,
      useCaseSensitiveFileNames: () => true,
      getNewLine: () => "\n",
    },
  )
  const sf = program.getSourceFile("/src/entry.tsx")
  const inputs = createInputTracer(program, "/src")
  const seeds = []
  function visit(n) {
    if (ts.isCallExpression(n) && n.expression.text === "seed") seeds.push(n)
    ts.forEachChild(n, visit)
  }
  visit(sf)
  return { results: seeds.map(inputs), inputs, seeds, sf }
}
const refs = (result) => result.origins.map((o) => o.ref)
const lines = (result) => refs(result).map((ref) => Number(ref.split(":")[1]))

// Only the requested property and argument can supply this value. Conditions,
// adjacent fields and uses of the result stay out of the reading list.
const direct = fixture([
  'const a = "opaque-a"',
  'const b = "opaque-b"',
  'const other = "opaque-c"',
  "const choose = true",
  "const data = {",
  "  other,",
  "  name: choose ?",
  "    a :",
  "    b,",
  "}",
  "function show(ignored, { box: { name: text } }) {",
  "  const copy = text",
  "  const result = seed(copy)",
  "  consume(result)",
  "}",
  "show(other, { box: data })",
  "function unrelated() { const show = () => {}; show(other, { box: other }) }",
])
const [one] = direct.results
assert.deepEqual(lines(one), [13, 12, 11, 16, 5, 7, 8, 1, 9, 2])
assert.deepEqual(one.gaps, [])
assert.doesNotMatch(JSON.stringify(one), /opaque|text|data|copy|consume/)
assert.deepEqual(direct.inputs(direct.seeds[0]), one)

// Renamed components, direct calls through a namespace and const aliases all
// resolve to the same definition. A same-name local component is unrelated.
const jsx = fixture(
  [
    "export const Card = (props: { item: { label: string } }) => {",
    '  const { label: value } = props["item"]',
    "  return seed(value)",
    "}",
  ],
  {
    "use.tsx": [
      'import { Card as Tile } from "./entry"',
      'import * as Panel from "./entry"',
      'const label = "opaque"',
      'const wrong = "opaque"',
      "const item = { label, wrong }",
      "const Alias = Tile",
      "const ui = <Alias",
      "  title={wrong}",
      "  item={item} />",
      "Panel.Card({ item })",
      "function Card(p) {}",
      "const other = <Card item={wrong} />",
    ],
    "specs/demo.spec.tsx": ['import { Card } from "../entry"', "Card({})"],
    "tests/demo.tsx": ['import { Card } from "../entry"', "Card({})"],
  },
)
assert.deepEqual(refs(jsx.results[0]), [
  "repo/entry.tsx:3",
  "repo/entry.tsx:2",
  "repo/entry.tsx:1",
  "repo/use.tsx:7",
  "repo/use.tsx:9",
  "repo/use.tsx:5",
  "repo/use.tsx:3",
  "repo/use.tsx:10",
])
assert.deepEqual(jsx.results[0].gaps, [])
const arrow = jsx.sf.statements[0].declarationList.declarations[0].initializer
const callers = jsx.inputs.callersOf(arrow)
assert.equal(callers.length, 2)
assert.equal(jsx.inputs.callersOf(arrow), callers)

// A late spread can overwrite the named input. A later explicit property wins.
const override = fixture([
  "export function Item({ value }) {",
  "  return seed(value)",
  "}",
  "const ignored = 1",
  "const actual = 2",
  "const first = <Item value={ignored} {...rest}/>",
  "const second = <Item {...rest} value={actual}/>",
]).results[0]
assert.deepEqual(lines(override), [2, 1, 6, 7, 5])
assert.match(override.gaps.join(), /展開/)

const defaults = fixture([
  "const fallback = 1",
  "const other = 2",
  "const entry = 3",
  "const tuple = [other, entry] as const",
  "function show(this: unknown, [_, value = fallback]) {",
  "  seed(value ?? fallback)",
  "}",
  "show(tuple)",
]).results[0]
assert.deepEqual(lines(defaults), [6, 5, 1, 8, 4, 3])
assert.deepEqual(defaults.gaps, [])

// Unsupported edges leave a reason. Do not use another call's arguments to
// stand in for its result. Never enter skipped files or follow mutable values.
const boundary = fixture(
  [
    'import { remote } from "./contract"',
    'import { fake } from "./tests/source"',
    "const original = 1",
    "let changing = original",
    "const result = transform(original)",
    "seed(changing)",
    "seed(result)",
    "seed(remote, fake, missing)",
    "seed(original[key])",
    "export function outer(x) { seed(x) }",
    "seed()",
    "function loop(x) { seed(x); loop(x) }",
  ],
  {
    "contract.d.ts": ["export declare const remote: string"],
    "tests/source.ts": ["export const fake = 1"],
  },
).results
assert.deepEqual(lines(boundary[0]), [6, 4])
assert.match(boundary[0].gaps.join(), /再代入/)
assert.deepEqual(lines(boundary[1]), [7, 5])
assert.match(boundary[1].gaps.join(), /戻り値/)
assert.deepEqual(refs(boundary[2]), ["repo/entry.tsx:8"])
assert.match(boundary[2].gaps.join(), /対象外/)
assert.match(boundary[3].gaps.join(), /添字/)
assert.match(boundary[4].gaps.join(), /呼び出し元/)
assert.deepEqual(boundary[5], { origins: [], gaps: [] })
assert.match(boundary[6].gaps.join(), /循環/)

// Memoization is field-sensitive. Long function aliases resolve once and
// malformed cycles elsewhere in the program do not stop indexing.
const aliases = fixture([
  "function run(p) { seed(p.left, p.right) }",
  "const left = 1",
  "const right = 2",
  "const box = { left, right }",
  "const x = y, y = x",
  "x(box)",
  ...Array.from({ length: 20 }, (_, i) => "const f" + i + " = " + (i ? "f" + (i - 1) : "run")),
  "f19(box)",
]).results[0]
assert.deepEqual(lines(aliases), [1, 27, 4, 2, 3])
assert.deepEqual(aliases.gaps, [])

// The shared index retains all sites. Only the reading list is capped.
const many = fixture([
  "function view(value) { seed(value) }",
  ...Array.from({ length: 20 }, (_, i) => "view(" + i + ")"),
  ...Array.from({ length: 30 }, (_, i) => "const a" + i + " = " + (i ? "a" + (i - 1) : "0")),
  "seed(a29)",
])
assert.equal(many.inputs.callersOf(many.sf.statements[0]).length, 20)
assert.equal(many.results[0].origins.length, 13)
assert.match(many.results[0].gaps.join(), /上限/)
assert.equal(many.results[1].origins.length, 24)
assert.match(many.results[1].gaps.join(), /上限/)
console.log("OK")
