"use strict"
// Synthetic sources only. Nothing here is taken from a reviewed project.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const createProgram = require("../scripts/engine/ast-try/projects.cjs")
const { parseChanges, analyze: guards } = require("../scripts/engine/parts/ts-guards.cjs")
const { analyze } = require("../scripts/engine/parts/return-use.cjs")

const source = "lib/mark.ts"
const shown = "site/view.tsx"
const draft = "studio/view.tsx"
const head = 'import { markKind } from "../lib/mark"\n'
const files = {
  [source]: [
    'export const markKind = (src: string | undefined): "stock" | "photo" | null => {',
    "  if (!src) return null",
    '  if (src[0] === "/") return "stock"',
    '  return src[0] === "h" ? "photo" : null',
    "}",
  ].join("\n"),
  // Every value has its own result here.
  [shown]:
    head +
    [
      "export function View({ src }: { src?: string }) {",
      "  const kind = markKind(src)",
      "  if (kind === null) return null",
      '  if (kind === "photo") return <img src={src} />',
      "  return <svg data-src={src} />",
      "}",
    ].join("\n"),
  // Here "stock" and null take the same path.
  [draft]:
    head +
    [
      "export function Draft({ src }: { src?: string }) {",
      '  const photo = markKind(src) === "photo"',
      '  if (markKind(src) === "photo") return <img src={src} />',
      "  return <svg data-src={src} hidden={photo} />",
      "}",
    ].join("\n"),
}
const body = (...rows) => head + ["export function Draft({ src }: { src?: string }) {", ...rows, "}"].join("\n")

function diff(file, text, added) {
  const rows = text.split("\n").map((s, i) => String(i + 1).padStart(4) + (!added || added.includes(i + 1) ? " + " : "   ") + s)
  return ["===== " + file, ...rows].join("\n") + "\n"
}
function probe(overrides = {}, changed = [draft], lines) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "return-use-"))
  try {
    const tree = { ...files, ...overrides }
    for (const [file, text] of Object.entries(tree)) {
      const full = path.join(root, file)
      fs.mkdirSync(path.dirname(full), { recursive: true })
      fs.writeFileSync(full, text)
    }
    const text = changed.map((file) => diff(file, tree[file], lines)).join("")
    return analyze(createProgram(root, ["."], true), root, parseChanges(text))
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
}
const none = (...args) => assert.deepEqual(probe(...args).questions, [])
const one = (...args) => {
  const { questions } = probe(...args)
  assert.equal(questions.length, 1)
  return questions[0]
}
const pairs = (q) => q.pairs.map((p) => p.slice().sort().join("|")).sort()

// Callers written in the same change are compared with each other.
const both = probe({}, [shown, draft])
assert.deepEqual(both.metrics, { functions: 1, wide: 0, sites: 2, questions: 1, pairs: 1 })
let q = both.questions[0]
assert.equal(q.kind, "戻り値の扱い")
assert.match(q.title, /markKind/)
assert.deepEqual(pairs(q), ['"stock"|null'])
assert.deepEqual(q.sites.map((s) => s.ref).sort(), ["repo/" + shown + ":3", "repo/" + draft + ":3"])
assert.deepEqual(q.peers, ["repo/" + source + ":1"])
for (const ref of [...q.sites.map((s) => s.ref), ...q.peers]) assert(q.fact.includes(ref))
assert.match(q.fact, /null／"photo"／"stock"|"photo"／null／"stock"|null／"stock"／"photo"/)
assert.match(q.fact, /"photo"／(null・"stock"|"stock"・null)/)
assert.doesNotMatch(JSON.stringify(q), /data-src|hidden/)
assert.match(q.fact, /どれも今回の変更にかかる。$/)
// Each place comes with where to read and where the differing values go.
const at = (question, file) => question.trace.find((t) => t.ref === "repo/" + file + ":3")
const enters = (t) => Object.fromEntries(t.enters.map((e) => [e.value, e.lines]))
assert.deepEqual(q.trace.map((t) => t.ref), ["repo/" + shown + ":3", "repo/" + draft + ":3"])
assert.equal(at(q, shown).scope, "repo/" + shown + ":2-7")
assert.deepEqual(at(q, shown).tests, [3, 4, 5])
assert.deepEqual(enters(at(q, shown)), { null: ["4"], '"stock"': [] })
assert.equal(at(q, draft).scope, "repo/" + draft + ":2-6")
assert.deepEqual(enters(at(q, draft)), { null: [], '"stock"': [] })
assert.match(q.trail[0], /site\/view\.tsx:3　利用先の範囲 2-7 行。判定の行 3、4、5。null のとき 4 行へ入る。/)
assert.match(q.trail[1], /(null・"stock"|"stock"・null) だけが入る分岐は機械では取り出せない。判定の行の先を読む。$/)
assert.match(q.ask, /入ってこないことは、反例なしの理由にならない/)
assert.doesNotMatch(q.ask, /届く/)

// Either side may be the changed one. The other side is listed as a peer.
q = one()
assert.deepEqual(q.sites, [{ ref: "repo/" + draft + ":3" }])
assert.deepEqual(q.peers, ["repo/" + shown + ":3", "repo/" + source + ":1"])
assert(q.fact.endsWith("今回の変更にかかる利用先は repo/" + draft + ":3。"))
q = one({}, [shown])
assert.deepEqual(q.sites, [{ ref: "repo/" + shown + ":3" }])
assert.deepEqual(q.peers, ["repo/" + draft + ":3", "repo/" + source + ":1"])

// A difference between callers this change did not touch is not raised.
none({}, [source])
none({ "studio/other.ts": "export const other = 1\n" }, ["studio/other.ts"])
const relay = head + "declare const send: (v: unknown) => void\nexport const relay = (src?: string) => send(markKind(src))\n"
none({ "studio/relay.ts": relay }, ["studio/relay.ts"])
// Only the changed lines of a caller count, including the lines of its tests.
assert.equal(probe({}, [draft], [1]).questions.length, 0)
assert.equal(probe({}, [draft], [4]).questions.length, 1)
assert.equal(probe({}, [shown], [4]).questions.length, 1)

// The same division everywhere raises nothing, however it is spelled.
const same = [
  ["  const kind = markKind(src)", "  if (kind === null) return null", '  return kind === "photo" ? 1 : 2'],
  ["  const kind = markKind(src)", "  if (kind == null) return null", '  return kind === "photo" ? 1 : 2'],
  ["  const kind = markKind(src)", "  if (!kind) return null", '  return kind !== "photo" ? 2 : 1'],
  ["  if (markKind(src) === null) return null", '  return markKind(src) === "photo" ? 1 : 2'],
  ["  switch (markKind(src)) {", '    case "photo":', "      return 1", '    case "stock":', "      return 2", "    default:", "      return null", "  }"],
  ["  switch (markKind(src)) {", '    case "photo":', "      return 1", "    case null:", "      return null", "  }", "  return 2"],
]
for (const rows of same) none({ [draft]: body(...rows) })

// Values that share one result are found through each way of testing.
const merged = [
  ["  switch (markKind(src)) {", '    case "photo":', "      return 1", '    case "stock":', "    case null:", "      return 2", "  }"],
  ["  switch (markKind(src)) {", '    case "photo":', "      return 1", "    default:", "      return 2", "  }"],
  ["  switch (markKind(src)) {", '    case "photo":', "      return 1", "    case null:", "    default:", "      return 2", "  }"],
  ['  return ["photo"].includes(markKind(src)) ? 1 : 2'],
  ['  return (markKind(src)) !== "photo" ? 2 : 1'],
]
for (const rows of merged) assert.deepEqual(pairs(one({ [draft]: body(...rows) })), ['"stock"|null'])
q = one({ [draft]: body('  return (["stock", "photo"] as const).includes(markKind(src)) ? 1 : null') })
assert.deepEqual(pairs(q), ['"photo"|"stock"'])
q = one({ [draft]: body("  return markKind(src) ? 1 : null") })
assert.deepEqual(pairs(q), ['"photo"|"stock"'])

// Where a value goes is read from each plain way of branching.
const routes = [
  [['  return markKind(src) === "photo" ? 1 : 2'], ["3"]],
  [['  return markKind(src) === "photo" && 1'], []],
  [["  const kind = markKind(src)", '  if (kind !== "photo") {', "    return 2", "  } else {", "    return 1", "  }"], ["4-6"]],
  [["  const kind = markKind(src)", '  if (!(kind === "photo")) return 2', "  return 1"], ["4"]],
  [["  switch (markKind(src)) {", '    case "photo":', "      return 1", "    default:", "      return 2", "  }"], ["7"]],
  [["  switch (markKind(src)) {", '    case "photo":', "      return 1", '    case "stock":', "    case null:", "      return 2", "  }"], ["8"]],
]
for (const [rows, lines] of routes) {
  const t = at(one({ [draft]: body(...rows) }), draft)
  assert.deepEqual(enters(t), { null: lines, '"stock"': lines }, rows.join("\n"))
}
// A value that returns early is not said to enter the tests after it.
const early = body("  const kind = markKind(src)", "  if (kind === null) return 0", '  return kind === "photo" ? 1 : 2')
q = one({ [shown]: early, [draft]: files[draft] }, [shown])
assert.deepEqual(enters(at(q, shown)), { null: ["4"], '"stock"': ["5"] })
// A return inside a callback leaves the callback only.
const inner = body(
  "  const run = () => {",
  '    if (markKind(src) !== "photo") return',
  "  }",
  '  return markKind(src) === "photo" ? run : 2',
)
q = one({ [draft]: inner }, [draft])
assert.deepEqual(enters(q.trace.find((t) => t.ref === "repo/" + draft + ":4")), { null: ["4", "6"], '"stock"': ["4", "6"] })

// A value that is passed on may be divided elsewhere: it is not called merged.
const passed = [
  ["  const kind = markKind(src)", '  if (kind === "photo") return 1', "  return String(kind)"],
  ["  const kind = markKind(src)", '  if (kind === "photo") return 1', "  return { kind }"],
  ["  let kind = markKind(src)", '  if (kind === "photo") return 1', "  return 2"],
  ["  const other: string = src || ''", "  return markKind(src) === other ? 1 : 2"],
  ['  return markKind(src) || "stock"'],
]
for (const rows of passed) none({ [draft]: body(...rows) })
// What it does test still counts against a caller that merges those values.
const nullOnly = body("  const kind = markKind(src)", "  if (kind === null) return null", "  return String(kind)")
q = one({ [shown]: nullOnly })
assert.deepEqual(pairs(q), ['"stock"|null'])
assert.match(q.fact, /残りは別の処理へ渡す/)

// Too few values to merge, or too many to compare.
const two = files[source].replace('"stock" | "photo" | null', '"photo" | null').replace('return "stock"', "return null")
none({ [source]: two })
const wide = files[source].replace('"stock" | "photo" | null', '"a" | "b" | "c" | "d" | "e" | "f" | "g" | "h" | "stock" | "photo" | null')
const skipped = probe({ [source]: wide })
assert.deepEqual(skipped.questions, [])
assert.equal(skipped.metrics.wide, 1)
const loose = files[source].replace('"stock" | "photo" | null', "string | null")
none({ [source]: loose })

// Test doubles are not callers.
none({ [draft]: files[shown].replace("View", "Draft"), "studio/view.test.tsx": files[draft] })

// The guard analysis carries the result and survives without it.
const root = fs.mkdtempSync(path.join(os.tmpdir(), "return-use-"))
try {
  for (const [file, text] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true })
    fs.writeFileSync(path.join(root, file), text)
  }
  const result = guards(root, diff(draft, files[draft]))
  assert.equal(result.returns.questions.length, 1)
  assert.deepEqual(guards(root, "").questions, [])
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
console.log("OK")
