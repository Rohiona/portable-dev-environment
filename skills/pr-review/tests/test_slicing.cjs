// Exercise the same differential entry point used during preparation.
"use strict"
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { analyze } = require("../scripts/engine/parts/ts-guards.cjs")

const source =
  'export function state(x:number): "live"|"draft"|null {return x>0 ? "live" : x<0 ? "draft" : null}'
const use = 'import {state} from "./source"\n'
const one = 'const s=state(n); if(s===null)return "missing"; if(s==="draft")return "draft"; return "live"'
const two = 'const s=state(n); if(s==="draft")return "draft"; return "live"'
const view = (body, prefix = use) => prefix + "export function View(n:number){\n" + body + "\n}"
function run(body, other = {}, changed = "panel.tsx") {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "slice-"))
  try {
    const repo = path.join(tmp, "repo"),
      before = path.join(tmp, "before")
    fs.mkdirSync(repo)
    fs.mkdirSync(before)
    const files = { "source.ts": source, "page.tsx": view(one), "panel.tsx": body, ...other }
    for (const [name, text] of Object.entries(files)) fs.writeFileSync(path.join(repo, name), text)
    fs.writeFileSync(path.join(before, "panel.tsx"), view("return null"))
    const diff =
      "===== " +
      changed +
      "\n" +
      files[changed]
        .split("\n")
        .map((s, i) => i + 1 + " + " + s)
        .join("\n")
    const r = analyze(repo, diff, before).returns
    assert.deepEqual(r.warnings, [])
    const panel = r.slices.find((s) => s.ref.startsWith("repo/panel.tsx:"))
    assert(panel)
    assert(!panel.gaps.includes("値の追跡処理が未完了"))
    const route = (v) => panel.routes.find((r) => r.value === v)
    return { r, panel, route }
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
  }
}

const label = (route) => route.ends.map((e) => e.label)
let { r, panel, route } = run(view(two))
assert.equal(r.questions.length, 1)
assert.equal(panel.before.scope, "before/panel.tsx:2-4")
assert.deepEqual(label(route("null")), ['"live"'])
assert.deepEqual(label(route('"draft"')), ['"draft"'])
assert(panel.inputs.some((x) => x.ref === "repo/panel.tsx:2"))
assert(r.questions[0].trace.some((t) => t.sliceId === panel.id))
assert.equal(run(view(one)).r.questions.length, 0)

// The split is identical. Only the result of one branch changed.
const terminal = run(view(one.replace('"missing"', '"live"')))
assert.deepEqual(terminal.r.questions[0].differences, ["null"])
assert.equal(terminal.r.questions[0].pairs.length, 0)
const guarded = run(
  view('const s=state(n); if(s===null)return "missing"; return s==="draft" ? "draft" : "live"'),
)
assert.deepEqual(label(guarded.route("null")), ['"missing"'])
assert.deepEqual(label(guarded.route('"live"')), ['"live"'])

// Keep the callback independent of the render pass. Ignore unrelated helpers.
// An unknown runtime precondition must be visible next to the possible call.
const ui = run(
  view(`const ref=useRef(null)
 const visible=state(n)==="draft"
 useEffect(()=>{if(state(n)==="draft")return; if(ref.current)register(ref.current)},[n])
 if(visible)return <i/>
 return <div><strong/></div>`),
)
assert.deepEqual(label(ui.route('"draft"')), ["i", "undefined"])
assert(label(ui.route("null")).includes("strong"))
assert(ui.route("null").ends.some((e) => e.conditional && e.label === "register"))
assert(!label(ui.route('"draft"')).includes("register"))
assert(ui.route("null").gaps.length)
const tabs = run(
  view(
    `const [tab]=useState(state(n)==="draft" ? "edit":"read")
 return tab==="edit" ? <Editor/> : <Viewer/>`,
    use + 'import {useState} from "react"\n',
  ),
)
assert(label(tabs.route("null")).includes("Viewer"))
assert(label(tabs.route('"draft"')).includes("Editor"))
assert(tabs.route("null").gaps.some((x) => x.includes("初回")))

// Resolution depends on declaration identity, never comments or a spelling.
const via = view(two.replace("state(n)", "classify(n)"), 'import {classify} from "./alias"\n')
const alias = { "alias.ts": 'export {state as classify} from "./source"' }
assert.equal(run(via, alias).r.questions.length, 1)
assert.deepEqual(run(via + "\n// state", alias).r.questions, run(via, alias).r.questions)
assert.equal(run(via, { "alias.ts": source.replace("state", "classify") }).r.questions.length, 0)
const relay = { "alias.ts": use + "export function classify(n:number){return state(n)}" }
assert.equal(run(via, relay).r.questions.length, 1)
const helper = 'export function display(s:"live"|"draft"|null){if(s==="draft")return "draft";return "live"}'
const call = run(view("return display(state(n))", use + 'import {display} from "./h"\n'), { "h.ts": helper })
assert.equal(call.r.questions.length, 1)
assert(call.route("null").ends.some((e) => e.ref === "repo/h.ts:1" && e.label === '"live"'))
const prop = run(view("return <Badge value={state(n)}/>", use + 'import {Badge} from "./h"\n'), {
  "h.tsx": 'export function Badge({value}:{value:string|null}){return value==="draft"?<i/>:<b/>}',
})
assert.equal(prop.r.questions.length, 1)
assert.deepEqual(label(prop.route("null")), ["Badge.value=null", "b"])
const field = run(view(two.replace("state(n)", "state(n).kind")), {
  "source.ts": 'export function state(n:number):{kind:"live"|"draft"|null}{return {kind:null}}',
  "page.tsx": view(one.replace("state(n)", "state(n).kind")),
})
assert.equal(field.r.questions.length, 1)
assert.equal(field.r.questions[0].declaration, "repo/source.ts:1")
const only = run(view(two), {}, "source.ts")
assert.equal(only.r.slices.length, 2)
assert.equal(only.r.questions.length, 0)
const event = run(
  view("return <button onClick={()=>display(state(n))}/>", use + 'import {display} from "./h"\n'),
  { "h.ts": helper },
)
assert(event.route("null").gaps.some((x) => x.includes("コールバック")))
const unknown = run(view("return send(state(n))"))
assert(unknown.route("null").gaps.length)
assert.equal(unknown.r.questions.length, 0)
console.log("OK declaration, transit, branch, conditional and incomplete slices")
