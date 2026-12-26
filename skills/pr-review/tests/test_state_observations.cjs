"use strict"

// Synthetic offline fixtures. Real review answers and application sources are never loaded.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { load } = require("../scripts/engine/ast-try/lib.cjs")
const analyze = require("../scripts/engine/parts/state-observations.cjs")

const SUCCESS = "success-reset",
  INTERRUPT = "cancel-scope",
  EVENT = "event-reset"
function probe(files, edit = {}, removeBefore = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-state-"))
  const dirs = process.env.DIRS
  try {
    process.env.DIRS = "."
    let diff = ""
    for (const [name, text] of Object.entries(files)) {
      const dest = path.join(root, name)
      fs.mkdirSync(path.dirname(dest), { recursive: true })
      fs.writeFileSync(dest, text)
      if (Object.keys(edit).length && !Object.hasOwn(edit, name)) continue
      const indices = edit[name]
      const lines = text.split("\n")
      diff += "===== " + name + "\n…\n"
      for (const [i, s] of lines.entries()) {
        const deleted = removeBefore[name]?.[i + 1]
        if (deleted) diff += "     - " + deleted + "\n"
        const tag = indices && !indices.includes(i + 1) ? "   " : " + "
        diff += String(i + 1).padStart(4) + tag + s + "\n"
      }
    }
    const L = load(root)
    const result = analyze(L, diff)
    assert.deepEqual(analyze(L, diff), result)
    for (const q of result) {
      assert.equal(q.kind, "状態")
      assert(q.sites.length > 0 && q.fact && q.ask)
      assert(!JSON.stringify(q).includes("NEVER_COPY"))
      const refs = [...q.sites.map((s) => s.ref), ...q.peers]
      assert.equal(new Set(refs).size, refs.length)
      for (const r of refs) {
        const [, p, n] = /^repo\/([^:]+):(\d+)$/.exec(r)
        assert(n > 0 && +n <= files[p].split("\n").length)
      }
    }
    return result
  } finally {
    if (dirs === undefined) delete process.env.DIRS
    else process.env.DIRS = dirs
    fs.rmSync(root, { recursive: true, force: true })
  }
}
const kinds = (qs) => qs.map((q) => q.category).sort()
const panel = [
  "import {useRef as cell} from 'react'",
  "declare function send(): Promise<string>",
  "declare function unrelated(): Promise<string>",
  "const changeRoute=()=>history.replaceState(null,'','/NEVER_COPY')",
  "export function TicketPanel(token:string, signal:AbortSignal){",
  "  const sent=cell<string|null>(null)",
  "  const announce=()=>{if(sent.current===token)return; sent.current=token}",
  "  const retry=()=>send().then(r=>{",
  "    display(r)",
  "  }).catch(e=>{",
  "    if (signal.aborted) return",
  "    sent.current=token",
  "    changeRoute()",
  "  })",
  "  const submit=()=>send().then(r=>{",
  "    sent.current=null",
  "    display(r)",
  "  }).catch(announce)",
  "  return null",
  "}",
  "export const padding=42",
].join("\n")
const screen = (src, edit) => probe({ "src/a.tsx": src }, edit ? { "src/a.tsx": edit } : {})
const qs = screen(panel)
assert.deepEqual(kinds(qs), [INTERRUPT, SUCCESS])
const success = qs.find((q) => q.category === SUCCESS)
const aborted = qs.find((q) => q.category === INTERRUPT)
assert.match(success.fact, /L16/)
assert.match(success.fact, /L8/)
assert.match(aborted.fact, /L11.*L12.*L13.*L4/)
assert.match(aborted.fact, /インスタンス/)
assert.deepEqual(kinds(screen(panel, [21])), [])
assert.deepEqual(kinds(screen(panel, [16])), [SUCCESS])
assert.deepEqual(kinds(screen(panel, [11])), [INTERRUPT])
assert.deepEqual(kinds(screen(panel, [9])), [SUCCESS])
assert.deepEqual(kinds(probe({ "a.tsx": panel }, { "a.tsx": [] }, { "a.tsx": { 9: "sent.current=null" } })), [
  SUCCESS,
])
assert.deepEqual(kinds(probe({ "a.tsx": panel }, { "a.tsx": [] }, { "a.tsx": { 21: "// removed" } })), [])
assert.deepEqual(kinds(screen(panel.replace("display(r)", "sent.current=null; display(r)"))), [INTERRUPT])
assert.deepEqual(kinds(screen(panel.replace("retry=()=>send()", "retry=()=>unrelated()"))), [INTERRUPT])
assert.deepEqual(kinds(screen(panel.replace("    changeRoute()", "    debug()"))), [SUCCESS])
assert.deepEqual(kinds(screen(panel.replace("if (signal.aborted) return", ""))), [SUCCESS])
assert.deepEqual(kinds(screen(panel.replace("history.replaceState", "window.history.replaceState"))), [
  INTERRUPT,
  SUCCESS,
])
assert.deepEqual(kinds(screen("const history = fake\n" + panel)), [SUCCESS])
assert.deepEqual(kinds(screen(panel.replace("if(sent.current===token)return;", ""))), [])
assert.deepEqual(kinds(screen(panel.replace("'react'", "'./helper'"))), [])
assert.deepEqual(
  kinds(screen(panel.replace("sent.current=null", "const sent=cell(null);sent.current=null"))),
  [INTERRUPT],
)
assert.deepEqual(
  kinds(screen(panel.replace("sent.current=null", "function neverCalled(){sent.current=null}"))),
  [INTERRUPT],
)
// A third success path may call the same service without using this gate.
const withExtra = panel.replace(
  "  return null",
  "  send().then(draw => render(draw)).catch(e => report(e))\n  return null",
)
assert.deepEqual(kinds(screen(withExtra)), [INTERRUPT, SUCCESS])
const fixed = withExtra.replace("display(r)", "sent.current=null; display(r)")
assert.deepEqual(kinds(screen(fixed)), [INTERRUPT])
const fixedHelper = panel
  .replace("  const retry", "  function release(){sent.current=null}\n  const retry")
  .replace("display(r)", "release();display(r)")
assert.deepEqual(kinds(screen(fixedHelper)), [INTERRUPT])
assert.deepEqual(
  kinds(
    screen(panel.replace("  })\n  const submit", "  }).finally(()=>{sent.current=null})\n  const submit")),
  ),
  [INTERRUPT],
)
const shared = panel
  .replace("    sent.current=token", "    window.dispatchEvent(new CustomEvent('shared'))")
  .replace("  const retry", "  window.addEventListener('shared',()=>{sent.current=token})\n  const retry")
assert.deepEqual(kinds(screen(shared)), [SUCCESS])
assert.deepEqual(kinds(screen(shared.replace("Listener('shared'", "Listener('different'"))), [])
assert.deepEqual(
  kinds(
    screen(panel.replace("import {useRef as cell}", "import * as React").replace("=cell", "=React.useRef")),
  ),
  [INTERRUPT, SUCCESS],
)
assert.deepEqual(kinds(probe({ "src/a.test.tsx": panel, "src/__tests__/file.tsx": panel })), [])
const save = [
  "import {useState} from 'react'",
  "declare function transmit():Promise<void>",
  "function Checkout(){",
  " const [done, setDone]=useState(false)",
  " const start=async()=>{try{await transmit();setDone(false)}catch(e){setDone(true)}}",
  " const again=async()=>{try{await transmit(); draw()}catch(e){ if(done){return} show(e)}}",
  " return null",
  "}",
].join("\n")
assert.deepEqual(kinds(screen(save)), [SUCCESS])
assert.deepEqual(kinds(screen(save.replace("draw()", "setDone(false)"))), [])
assert.deepEqual(
  kinds(screen(save.replace("await transmit();setDone(false)", "setDone(false);await transmit()"))),
  [],
)

const store = [
  "let requested=false",
  "export const start=()=>{requested=true}",
  "export const active=()=>requested",
  "window.addEventListener('pagehide',()=>{requested=false})",
  "export function getTicket(a:boolean){return fetch('NEVER_COPY').catch(()=>null)}",
  "export const unrelated=123",
].join("\n")
const use =
  "import {active as chosen, getTicket} from './flag'\nexport const openPage=()=>getTicket(!chosen())"
const modules = (mod, edits = {}, user = use) => probe({ "flag.ts": mod, "entry.ts": user }, edits)
const event = modules(store)
assert.deepEqual(kinds(event), [EVENT])
assert.match(event[0].fact, /pagehide/)
assert.match(event[0].fact, /entry\.ts:2/)
assert.match(event[0].fact, /null.*L5/)
assert.deepEqual(kinds(modules(store, { "entry.ts": [2] })), [EVENT])
assert.deepEqual(kinds(modules(store, { "flag.ts": [2] })), [EVENT])
assert.deepEqual(kinds(modules(store, { "flag.ts": [6] })), [])
assert.deepEqual(kinds(modules(store.replace("()=>null", "()=>{requested=false;return null}"))), [])
assert.deepEqual(kinds(modules(store + "\nexport function reset(){requested=false}")), [])
assert.deepEqual(
  kinds(modules(store, {}, "function active(){return true}\nfunction openPage(){return active()}")),
  [],
)
assert.deepEqual(kinds(modules(store.replace("requested=true", "requested=maybe"))), [])
assert.deepEqual(kinds(modules(store.replace("'pagehide'", "'other'"))), [])
console.log("OK state transitions, scope and event controls")
