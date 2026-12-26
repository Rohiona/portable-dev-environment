"use strict"
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { load } = require("../scripts/engine/ast-try/lib.cjs")
const unionUse = require("../scripts/engine/parts/union-use.cjs")

const definition = "packages/model/source.ts"
const editor = "packages/form/panel.tsx"
const reader = "packages/view/card.ts"
const files = {
  "tsconfig.json": JSON.stringify({ compilerOptions: { paths: { "@model": ["./packages/model/index"] } } }),
  [definition]: [
    "export type Feed =",
    "  | { channel: 'record'; id: string }",
    "  | { channel: 'link'; url: string }",
    "  | {",
    "      channel: 'audio'",
    "      data: string // omit this comment",
    "    }",
  ].join("\n"),
  "packages/model/index.ts": "export type { Feed as Input } from './source'",
  [editor]:
    "import type { Input as Item } from '@model'\ntype Value = Item\nexport interface Panel {\n  value?: Value\n  fallback: Item\n}",
  [reader]: "import type * as Data from '@model'\nexport type Card = {\n  feed: Data.Input | null\n}",
  "packages/other.ts": "type Feed = {channel:'unrelated'}\nexport type Box = { value: Feed }",
  "packages/ignored.spec.ts": "import {Input} from '@model'\nexport type Preview = { value: Input }",
  "packages/legacy.d.ts": "import {Input} from '@model'\nexport type Legacy = { value: Input }",
  "packages/tests/double.ts": "import {Input} from '@model'\nexport type Double = { value: Input }",
  "packages/argument.ts": "import {Input} from '@model'\nexport function show(item: Input) {}",
  "packages/comment.ts": "// type Copy = { value: Feed }",
}
function diff(file, source, added, deleted = []) {
  const rows = source.split("\n").map((s, i) => {
    const old = i + 1 === added[0] ? deleted.map((s) => "     - " + s + "\n").join("") : ""
    return old + String(i + 1).padStart(4) + (added.includes(i + 1) ? " + " : "   ") + s
  })
  return ["===== " + file, "…", ...rows].join("\n") + "\n"
}
function probe(overrides = {}, added = [4, 5, 6, 7], deleted = [], extra = "") {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "union-use-"))
  const previous = process.env.DIRS
  try {
    const tree = { ...files, ...overrides }
    for (const [file, text] of Object.entries(tree)) {
      const full = path.join(root, file)
      fs.mkdirSync(path.dirname(full), { recursive: true })
      fs.writeFileSync(full, text)
    }
    process.env.DIRS = "."
    return unionUse(load(root), diff(definition, tree[definition], added, deleted) + extra)
  } finally {
    if (previous === undefined) delete process.env.DIRS
    else process.env.DIRS = previous
    fs.rmSync(root, { recursive: true, force: true })
  }
}

const questions = probe()
assert.equal(questions.length, 1)
const [q] = questions
assert.equal(q.kind, "共有型")
assert.deepEqual(q.sites, [{ ref: "repo/" + definition + ":5" }])
assert.deepEqual(q.peers.slice().sort(), ["repo/" + editor + ":4", "repo/" + reader + ":3"])
for (const ref of [...q.peers, q.sites[0].ref]) assert(q.fact.includes(ref))
assert.match(q.title, /Feed.*channel.*audio/)
assert.match(q.fact, /Panel\.value/)
assert.match(q.fact, /Card\.feed/)
assert.match(q.ask, /編集画面.*利用者/)
assert.doesNotMatch(JSON.stringify(q), /omit this comment|data: string/)

// A restricted property in one file leaves only one independent consumer,
// even though the other consumer has two properties of the shared type.
const narrowed =
  "import type { Input } from '@model'\ntype Local = Exclude<Input, { channel: 'audio' }>\nexport type Card = { feed: Local }"
assert.deepEqual(probe({ [reader]: narrowed }), [])
assert.deepEqual(probe({}, undefined, [], diff(reader, files[reader], [3])), [])
assert.deepEqual(probe({}, [1, 2, 3, 4, 5, 6, 7]), [])
const inline = "export type Feed = { channel: 'record' } | { channel: 'link' }"
const withNew = inline + " | { channel: 'audio' }"
assert.equal(probe({ [definition]: withNew }, [1], [inline]).length, 1)
assert.deepEqual(probe({ [definition]: withNew }, [1], [withNew.replaceAll("'", '"')]), [])
assert.deepEqual(probe({ [definition]: inline + " // channel: 'audio'" }, [1], [inline]), [])
assert.deepEqual(
  probe(
    { [definition]: "export type Feed = string | number | boolean" },
    [1],
    ["export type Feed = string | number"],
  ),
  [],
)
assert.deepEqual(
  probe({ [definition]: inline + " | { channel: 'link'; other: string }" }, [1], [inline]),
  [],
)
assert.deepEqual(probe({ [definition]: inline + " | { channel?: 'audio' }" }, [1], [inline]), [])
const base = "export type Feed = { code: 1 } | { code: 2 }"
const composite =
  "import type { Input } from '@model'\nexport type Card = { title: string } & { feed: Input }"
assert.equal(probe({ [reader]: composite, [definition]: base + " | { code: 3 }" }, [1], [base]).length, 1)
console.log("OK")
