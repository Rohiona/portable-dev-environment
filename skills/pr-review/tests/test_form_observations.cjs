"use strict"
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { ts, load } = require("../scripts/engine/ast-try/lib.cjs")
const observe = require("../scripts/engine/parts/form-observations.cjs")

function probe(main, lines, { old, peer, pairs = [], extra = {} } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "form-case-"))
  const dirs = process.env.DIRS
  try {
    process.env.DIRS = "src"
    const files = { "src/main.tsx": main, ...extra }
    if (peer) files["src/other/peer.tsx"] = peer
    for (const [f, text] of Object.entries(files)) {
      const file = path.join(root, f)
      assert(file.startsWith(root + path.sep))
      fs.mkdirSync(path.dirname(file), { recursive: true })
      fs.writeFileSync(file, text)
    }
    const L = load(root)
    const defs = new Map()
    for (const sf of L.srcs) {
      for (const t of sf.statements.filter(L.isTop)) defs.set(L.nameOf(t), t)
    }
    const likePairs = pairs.map(([a, b]) => [defs.get(a), defs.get(b), 0.7])
    const diff = ["===== src/main.tsx", ...lines.map((i) => i + " + " + main.split("\n")[i - 1])]
    function before(file) {
      assert.equal(file, "src/main.tsx")
      return old && ts.createSourceFile("/previous/" + file, old, ts.ScriptTarget.Latest, true)
    }
    const result = observe(L, diff.join("\n"), { likePairs, before })
    for (const q of result) {
      assert(q.title && q.ask && q.sites.length)
      assert.doesNotMatch(JSON.stringify(q), /DO_NOT_ECHO|\/previous\//)
      for (const ref of [...q.sites.map((s) => s.ref), ...q.peers]) {
        const [, file, line] = /^repo\/(.+):(\d+)$/.exec(ref)
        assert(files[file]?.split("\n")[+line - 1]?.trim(), ref)
        assert(q.fact.includes(ref), ref)
      }
      for (const s of q.sites) assert(lines.some((i) => s.ref === "repo/src/main.tsx:" + i))
    }
    return result
  } finally {
    if (dirs === undefined) delete process.env.DIRS
    else process.env.DIRS = dirs
    fs.rmSync(root, { recursive: true, force: true })
  }
}

const form = `import Field from "./field"
export const Form = () => <>
  <Field value={value.a} onChange={save} disabled={locked} />
  <Field checked={value.b} onChange={save} disabled={locked} />
  <Field value={value.amount}
    onChange={save} />
  <Field checked={value.amount} onChange={save} />
</>`
const [control] = probe(form, [6, 7], { old: form.replace("onChange={save} />", "onChange={edit} />") })
assert.equal(control.kind, "設定欄")
assert.match(control.title, /value\.amount/)
assert.match(control.fact, /変更前にも/)
assert.match(control.fact, /disabled=\{locked\}/)
const extra = form.replaceAll("{value.amount}", "{value.flag ?? false}").replaceAll("{locked}", "{!!flags.busy}")
assert.match(probe(extra, [5])[0].title, /value\.flag/)
assert.match(probe(extra, [5])[0].fact, /disabled=\{!!flags.busy\}/)
assert.deepEqual(control.sites, [{ ref: "repo/src/main.tsx:6" }, { ref: "repo/src/main.tsx:7" }])
assert.deepEqual(control.peers, ["repo/src/main.tsx:3", "repo/src/main.tsx:4"])
assert.deepEqual(probe(form, [3]), [])
assert.deepEqual(probe(form, []), [])
assert.equal(probe(form.replace("checked={value.amount}", "checked={value.other}"), [5, 7]).length, 2)
assert.doesNotMatch(probe(form, [5])[0].fact, /変更前/)
const old = form.replaceAll("onChange={save} />", "onChange={save} disabled={locked} />")
assert.match(probe(form, [5], { old })[0].fact, /変更前は.*指定があり/)
assert.equal(probe(form.replaceAll("{value.amount}", "{read('DO_NOT_ECHO')}"), [5]).length, 1)
for (const variant of [
  form.replace("disabled={locked}", "disabled={busy}"),
  form.replace("disabled={locked}", ""),
  form.replaceAll("disabled={locked}", "disabled={false}"),
  form.replace("disabled={locked}", "{...props} disabled={locked}"),
  form.replace("onChange={save}", "onClick={save}"),
  form.replace("value={value.a}", 'title="a"'),
  form.replace("value={value.amount}", "value={value.amount} {...props}"),
  form.replace("() =>", "(Field) =>"),
  form.replace('import Field from "./field"', "const Field = create()"),
]) assert.deepEqual(probe(variant, [5]), [])

// Restrict comparisons to the matched definitions. Same spelling in a
// different module or a different export from the same module is insufficient.
const one = `import {Field as Input} from "./ui"
const Form = () => <Input checked={value?.active} onChange={save} />`
const peer = `import {Field} from "../ui"
const Other = () => <>
  <Field value={a} onChange={edit} disabled={busy} />
  <Field value={b} onChange={edit} disabled={busy} />
</>
const Unrelated = () => <Field value={c} onChange={save} disabled={other} />`
const pairs = [["Form", "Other"]]
assert.deepEqual(probe(one, [2], { peer }), [])
const [outside] = probe(one, [2], { peer, pairs })
assert.deepEqual(outside.peers, ["repo/src/other/peer.tsx:3", "repo/src/other/peer.tsx:4"])
assert.match(outside.title, /value\?\.active/)
assert.equal(probe(one, [2], { peer, pairs, extra: { "src/ui.tsx": "export const Field = () => null" } }).length, 1)
const adjacent = one.replace("=> ", "=> <><Input value={x} onChange={save} disabled={busy} />") + "</>"
const singlePeer = peer.replace("disabled={busy}", "")
assert.equal(probe(adjacent, [2], { peer: singlePeer, pairs }).length, 1)
assert.deepEqual(probe(one + "\n" + peer.replace("../ui", "./ui"), [2]), [])
for (const other of [
  peer.replace("../ui", "./ui"),
  peer.replace("{Field}", "{OtherField as Field}"),
  peer.replace("disabled={busy}", ""),
]) assert.deepEqual(probe(one, [2], { peer: other, pairs: [...pairs, ...pairs] }), [])

for (const tag of ["input", "textarea", "select"]) {
  const main = `export function Form({hint: help, onBlur}) {
  const handle = () => onBlur()
  return <${tag}
    placeholder={help}
    onBlur={handle} />
}`
  const base = main.replace("placeholder={help}", "")
  const other = `const Other = () => <${tag}></${tag}>`
  const params = { old: base, peer: other, pairs }
  const questions = probe(main, [4, 5], params)
  assert.equal(questions.length, 1)
  const [q] = questions
  assert.equal(q.kind, "入力属性")
  assert.match(q.title, /placeholder/)
  assert.deepEqual(q.sites, [{ ref: "repo/src/main.tsx:4" }])
  assert.deepEqual(q.peers, ["repo/src/other/peer.tsx:1"])
  const callback = main.replace("onBlur={handle}", "onBlur={onBlur}")
  assert.match(probe(callback, [5], { ...params, old: base.replace("onBlur={handle}", "") })[0].title, /onBlur/)
  assert.deepEqual(probe(main, [4], { ...params, old: "const broken = (" }), [])
  assert.deepEqual(probe(main, [5], params), [])
  for (const options of [
    { pairs: [] },
    { old: undefined },
    { old: main.replace("placeholder={help}", 'placeholder="prior"') },
    { old: base.replace("Form", "Another") },
    { old: base.replace("onBlur={handle}", "{...props}") },
    { peer: other.replace("><", " placeholder={hint}><") },
    { peer: other.replace("><", " {...props}><") },
    { peer: other.replace("=>", `=> flag ? <${tag} {...props} /> :`) },
  ]) assert.deepEqual(probe(main, [4], { ...params, ...options }), [])
  for (const variant of [
    main.replace("placeholder={help}", "placeholder={help || ''}"),
    main.replace("placeholder={help}", "placeholder={help} {...rest}"),
    main.replace("placeholder={help}", "placeholder={handle}"),
    main.replace("placeholder={help}", "placeholder={onBlur()}"),
    main.replace("return ", `return flag ? <${tag} /> : `),
    main.replace("return ", "return ({help}) => "),
  ]) assert.deepEqual(probe(variant, [4], params), [])
}
// Compare a removed visibility condition with the same setting on a related screen.
const visible = `import { Field } from "./controls"
export const Form = ({ data, scope }) => <section>
  <label>
    <Field checked={data.visible} onChange={save} />
  </label>
</section>`
const guarded = visible.replace("  <label>", '  {scope?.mode === "DO_NOT_ECHO" && (<label>')
  .replace("</label>", "</label>)}")
const matching = guarded.replace("Form", "Other").replace("./controls", "../controls")
const compare = { old: guarded, peer: matching, pairs }
const [visibility] = probe(visible, [4], compare)
assert.equal(visibility.kind, "表示条件")
assert.deepEqual(visibility.sites, [{ ref: "repo/src/main.tsx:4" }])
assert.deepEqual(visibility.peers, ["repo/src/other/peer.tsx:3", "repo/src/other/peer.tsx:4"])
assert.match(visibility.fact, /変更前/)
assert.match(visibility.ask, /同じ/)
for (const opts of [
  { old: visible },
  { old: undefined },
  { old: guarded.replace("visible", "different") },
  { old: guarded.replace("</label>", "<Field checked={data.visible} onChange={save} /></label>") },
  { peer: matching.replace("DO_NOT_ECHO", "different") },
  { peer: matching.replace("../controls", "unrelated") },
  { peer: matching.replace("checked=", "value=") },
  { peer: matching.replace("data.visible", "data.different") },
  { peer: matching.replace("onChange={save}", "onChange={save} {...props}") },
  { peer: matching.replace("</label>", "<Field checked={data.visible} onChange={save} /></label>") },
  { peer: matching.replace("<label>", "<label>{scope.valid && ").replace("</label>", "}</label>") },
  { pairs: [] },
]) assert.deepEqual(probe(visible, [4], { ...compare, ...opts }), [])
assert.deepEqual(probe(guarded, [4], compare), [])
assert.deepEqual(probe(visible, [2], compare), [])
const toTernary = s => s.replace("&& (", "? (").replace("</label>)}", "</label>) : null}")
assert.equal(probe(visible, [4], { ...compare, old: toTernary(guarded), peer: toTernary(matching) }).length, 1)
assert.deepEqual(probe(toTernary(guarded), [4], compare), [])
assert.deepEqual(probe(visible.replace("onChange={save}", "onChange={save} {...options}"), [4], compare), [])
const duplicate = visible.replace("</label>", "<Field checked={data.visible} onChange={save} /></label>")
assert.deepEqual(probe(duplicate, [4], compare), [])
const constant = s => s.replace('scope?.mode === "DO_NOT_ECHO"', "true")
assert.deepEqual(probe(visible, [4], { ...compare, old: constant(guarded), peer: constant(matching) }), [])

// A third consumer can fall outside the two nearest textual matches.
// With a resolved component declaration it must still appear.
const declared = {
  ...compare,
  extra: {
    "src/controls.ts": "export function Field() {return null}",
    "src/other/far.tsx": matching.replace("Other", "Remote"),
  }
}
const [expanded] = probe(visible, [4], declared)
assert(expanded.peers.includes("repo/src/other/far.tsx:3"))
assert(expanded.peers.includes("repo/src/other/peer.tsx:3"))
assert.deepEqual(probe(visible, [4], { ...declared, pairs: [] }), [expanded])
console.log("OK")
