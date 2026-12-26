"use strict"

const fs = require("node:fs")
const path = require("node:path")
const os = require("node:os")
const assert = require("node:assert/strict")
const { analyze } = require("../scripts/engine/parts/ts-guards.cjs")

function probe(files, changed) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "guard-case-"))
  try {
    for (const [name, text] of Object.entries(files)) {
      const f = path.resolve(root, name)
      assert(f.startsWith(root + path.sep))
      fs.mkdirSync(path.dirname(f), { recursive: true })
      fs.writeFileSync(f, text)
    }
    const diff = changed
      .map(
        (f) =>
          "===== " +
          f +
          "\n" +
          files[f]
            .split("\n")
            .map((s, i) => String(i + 1).padStart(4) + " + " + s)
            .join("\n"),
      )
      .join("\n")
    const { questions, metrics } = analyze(root, diff)
    assert.equal(questions.length, metrics.questions)
    for (const q of questions) {
      assert(q.peers.length >= 2 && q.differing.length)
      for (const { ref } of q.sites) assert(q.fact.includes(ref))
      for (const ref of [q.declaration, ...q.peers, ...q.sites.map((s) => s.ref)]) {
        const [, f, i] = /^repo\/(.+):(\d+)$/.exec(ref)
        assert(files[f] && files[f].split("\n")[i - 1]?.trim(), ref)
      }
    }
    return questions
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
}

function evaluate(cases) {
  return cases.map(({ name, files, changed, expected, fixed }) => {
    const refs = (f) =>
      probe(f, changed)
        .flatMap((q) => q.sites.map((s) => s.ref))
        .sort()
    const want = expected.map(({ file, line }) => "repo/" + file + ":" + line).sort()
    const seen = refs(files)
    const remain = want.length ? refs({ ...files, ...fixed }) : []
    return { name, want, seen, remain, ok: JSON.stringify(want) === JSON.stringify(seen) && !remain.length }
  })
}

function controls() {
  const old = {
    "shared.ts": "export type Row = { quantity?: number | null, shown: boolean | null }",
    "peers.ts":
      "import { Row } from './shared'\n" +
      "export const a=(x: Row) => x.quantity ?? 7\n" +
      "export const b=(y: Row) => y.quantity ?? 7\n" +
      "export const c=(r: Row) => r.shown ?? true\n" +
      "export const d=(r: Row) => r.shown ?? true\n",
  }
  const check = (code) =>
    probe(
      {
        ...old,
        "new.ts":
          "import { Row as RecordType } from './shared'\n" +
          "export function view(x: RecordType, other: RecordType) {\n" +
          code +
          "\n}",
      },
      ["new.ts"],
    )
  assert.deepEqual(check("return x.shown || true")[0].differing, ["false"])
  assert.deepEqual(check("if(other.quantity===0) return 0;\nreturn x.quantity || 7")[0].differing, ["0"])
  assert.deepEqual(check("if(x.quantity===0) {log()} \nreturn x.quantity || 7")[0].differing, ["0"])
  assert.deepEqual(check("if(x.quantity===0) {return 0} \nreturn x.quantity || 7"), [])
  assert.deepEqual(check("return x.quantity || 0"), [])
  assert.deepEqual(check("return x.quantity != null ? x.quantity : 7"), [])
  assert.deepEqual(check("const y = x.quantity;\nreturn y || 7")[0].differing, ["0"])
  assert.deepEqual(check("return (x as any).quantity || 7"), [])
  assert.deepEqual(check("return (x.quantity == null || x.quantity === 0) ? 7 : x.quantity")[0].differing, [
    "0",
  ])
  const one = {
    ...old,
    "peers.ts": old["peers.ts"].replace("y.quantity ?? 7", "7"),
    "new.ts": "import {Row} from './shared'\nexport const v=(x:Row)=>x.quantity||7",
  }
  assert.deepEqual(probe(one, ["new.ts"]), [])
}

module.exports = { probe }
if (require.main === module) {
  const result = evaluate(require("./fixtures/guard-cases.json"))
  if (process.argv.includes("--json")) console.log(JSON.stringify(result, null, 2))
  else {
    assert.deepEqual(
      result.filter((r) => !r.ok),
      [],
    )
    controls()
    console.log("OK", result.length, "fixtures + controls")
  }
}
