"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { load } = require("../scripts/engine/ast-try/lib.cjs")
const related = require("../scripts/engine/parts/related.cjs")

const tree = {
  "tsconfig.json": JSON.stringify({compilerOptions: {paths: {"@defs": ["./shared/index"]}}}),
  "shared/math.ts": [
    "export function fee(price: number) {",
    "  return price + 1",
    "}",
    "export interface Price { amount: number }",
    "export class Scale {",
    "  total(value: number) { return value * 2 }",
    "}",
  ].join("\r\n"),
  "shared/index.ts": "export {fee as priceFee, Price, Scale} from './math'",
  "app/total.ts": [
    "import { priceFee as add, Price, Scale } from '@defs'",
    "export function total(item: Price) {",
    "  return new Scale().total(add(item.amount))",
    "}",
  ].join("\n"),
  "app/panel.tsx": "import {total as render} from './total'\nexport const show = render({amount: 1})\n",
  "app/other.ts": "function total(item:any){return 2}\nexport const x = total({})",
  "app/consumer.ts": "import type {Price as Item} from '@defs'\nexport const example: Item = {amount: 2}",
  "app/card.tsx": "export default function Card(){\n return <div />\n}",
  "app/view.tsx": "import Alias from './card'\nexport const view = <Alias/>",
  "app/test.test.ts": "import {total} from './total'\ntotal({amount: 3})",
  "app/comment.ts": "// total has a different name",
  "app/overloads.ts": "export function sum(a:number):number\nexport function sum(a:string):string\nexport function sum(a:any){return a}\n",
  "app/ambiguous.ts": "import {sum} from './overloads'\nexport const avg = sum(1)",
  "app/local.ts": "function normalize(a:number){return a}\nexport const local = normalize(1)\n",
}

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "review-links-"))
const prior = process.env.DIRS
try {
  for (const [file, text] of Object.entries(tree)) {
    const dest = path.join(tmp, file)
    fs.mkdirSync(path.dirname(dest), {recursive: true})
    fs.writeFileSync(dest, text)
  }
  process.env.DIRS = "."
  const L = load(tmp)
  const sources = new Map(L.srcs.map((s) => [L.rel(s.fileName), s]))
  function edges(file, line) {
    const d = "===== " + file + "\n" + line + " + changed\n"
    const result = related(L, d, sources)
    assert.equal(result.limited, false)
    assert.deepEqual(result, related(L, d, sources))
    for (const item of result.links) {
      assert.equal(item.file, file)
      assert.equal(item.line, line)
      assert(item.start > 0 && item.start <= item.anchor && item.anchor <= item.end)
      assert(item.end <= tree[item.path].trimEnd().split("\n").length)
      assert(!("text" in item))
    }
    return result.links
  }
  const e = edges("app/total.ts", 3)
  assert(e.some((x) => x.kind === "definition" && x.path === "shared/math.ts" && x.start === 1 && x.end === 3))
  assert(e.some((x) => x.kind === "definition" && x.path === "shared/math.ts" && x.start === 6))
  assert(e.some((x) => x.kind === "usage" && x.path === "app/panel.tsx" && x.anchor === 2))
  assert(!e.some((x) => /other|comment|test/.test(x.path)))
  assert(edges("app/card.tsx", 2).some((x) => x.path === "app/view.tsx"))
  assert(edges("shared/math.ts", 4).some((x) => x.path === "app/consumer.ts" && x.anchor === 2))
  assert(edges("shared/math.ts", 2).some((x) => x.path === "app/total.ts" && x.anchor === 3))
  assert(edges("app/local.ts", 2).some((x) => x.start === 1 && x.end === 1))
  assert(!edges("app/ambiguous.ts", 2).some((x) => x.path === "app/overloads.ts"))
  assert.deepEqual(edges("app/total.ts", 1), [])
  assert.deepEqual(related(L, "", sources), {links: [], limited: false})
  console.log("OK")
} finally {
  if (prior === undefined) delete process.env.DIRS
  else process.env.DIRS = prior
  fs.rmSync(tmp, {recursive: true, force: true})
}
