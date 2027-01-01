"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { scanner } = require("../scripts/engine/impact/contract-ports.cjs")
const { scan } = require("../scripts/engine/impact/shared-member.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "shared-member-"))
try {
  const files = []
  function put(name, text, lines) {
    const file = path.join(root, "repo", name)
    fs.mkdirSync(path.dirname(file), { recursive: true })
    fs.writeFileSync(file, text)
    if (lines) files.push({ path: name, repo: lines })
  }
  const config = `export const config = {
  heading: {
    display: "block",
    width: 20
  },
  body: {}
} as const
export let mutable = { heading: {} }
export const replaced = { heading: {}, ...other }
export const duplicate = { heading: {}, heading: {} }`
  put("config.ts", config, [3, 4, 8, 9, 10])
  const widget = `import { config as c, mutable, replaced, duplicate } from "./config"
const other = { heading: {} }
export function Label({hint: tip, children}) {
  return <>{tip && <span style={c.heading}>{children}</span>}</>
}
export const Direct = props => props.hint ? <View config={c["heading"]}/> : null
export function Early(props) {
  const {hint: show} = props
  if (!show) return null
  return <View {...c.heading}/>
}
export const Unconditional = () => <View config={c.heading}/>
export const Bad = ({c}) => <View a={c.heading} b={mutable.heading} c={other.heading}/>
export const Broken = () => <View a={replaced.heading} b={duplicate.heading} c={c.body} d={c[field]}/>
export function Local() {
  const config = {heading: {}}
  return <View options={config.heading}/>
}
export const ShadowGuard = ({hint}) => {
  if (true) { const hint = other; return hint && <View options={c.heading}/> }
}`
  put("widget.tsx", widget, [16])
  put("wrapper.tsx", `import { Label as Base } from "./widget"
export function Wrapper({children, vertical, ...rest}) {
  if (vertical) return <Base mode="narrow" {...rest}>{children}</Base>
  return <Base {...rest}/>
}
export const Outer = props => <Wrapper {...props}/>
export const Consumed = ({hint, ...rest}) => <Base {...rest}/>
export const Blocked = props => <Base {...props} hint={false}/>`)
  put("other.tsx", "export function Label() { return null }")
  put("app.tsx", `import {Label as Target, Direct, Early, Unconditional} from "./widget"
import {Label} from "./other"
import {Outer, Wrapper, Consumed, Blocked} from "./wrapper"
export function App({dynamic, options}) {
  return <>
    <Target hint />
    <Target hint={false} />
    <Target />
    <Target hint={dynamic()} />
    <Target hint {...options} />
    <Target {...options} hint={false}/>
    <Target {...options} hint="shown"/>
    <Target hint={0}/><Target hint={null}/><Target hint=""/><Target hint={undefined}/>
    <Target {...{hint: false}}/>
    <Target hint={<b/>}/>
    <Label hint/>
    <Wrapper hint={false}/><Wrapper/>
    <Wrapper hint="wrapped"/>
    <Outer hint={dynamic}/>
    <Consumed hint/><Blocked hint/>
    <Direct hint/><Direct hint={false}/>
    <Early hint/><Early/>
    <Unconditional/>
  </>
}
export function Shadow(Target) { return <Target hint/> }`, [9])
  for (const file of ["a.test.tsx", "a.spec.tsx", "__tests__/a.tsx", "tests/a.tsx", "fixtures/a.tsx", "a.stories.tsx"])
    put(file, `import {Label} from "${file.includes("/") ? "../widget" : "./widget"}"; const x = <Label hint/>`)
  put("type.tsx", `import type {config} from "./config"
import type {Label} from "./widget"
export const Fake = () => <Label hint config={config.heading}/>`)
  put("broken.tsx", 'import {Label} from "./widget"; const x = <Label hint/>; if (')
  const ctx = context({ root, files }, "repo"), tools = scanner(ctx)
  const facts = scan(ctx, tools)
  assert.deepEqual(facts.map((f) => f.component), ["Label", "Direct", "Early", "Unconditional", "ShadowGuard"])
  assert.equal(new Set(facts.map((f) => f.id)).size, facts.length)
  const [label, direct, early, plain, shadow] = facts
  for (const fact of facts) {
    assert.equal(fact.object, "config")
    assert.equal(fact.field, "heading")
    assert.deepEqual(fact.site, { file: "config.ts", line: 2, end: 5, start: config.indexOf("heading") })
    assert.deepEqual(fact.changedLines, [3, 4])
    assert.equal(fact.ownerChanged, false)
    assert.equal(fact.fingerprint, label.fingerprint)
    assert.ok(tools.byId.has(fact.owner))
    assert.ok(fact.callers.every((c) => c.site.file === "app.tsx"))
  }
  assert.deepEqual(label.guard, { file: "widget.tsx", line: 4, end: 4, start: widget.indexOf("tip &&") })
  assert.deepEqual(label.use, { file: "widget.tsx", line: 4, end: 4, start: widget.indexOf("style=") })
  assert.equal(label.prop, "hint")
  const callers = (fact) => fact.callers.map((c) => [c.site.line, c.certainty, c.changed, c.via.map((v) => v.line)])
    .sort((a,b) => a[0] - b[0])
  assert.deepEqual(callers(label), [
    [6, "explicit", false, []],
    [9, "conditional", true, []],
    [10, "unknown", false, []],
    [12, "explicit", false, []],
    [15, "explicit", false, []],
    [18, "explicit", false, [3, 4]],
    [19, "conditional", false, [6, 3, 4]],
  ])
  assert.equal(direct.prop, "hint")
  assert.equal(early.prop, "hint")
  assert.deepEqual(callers(direct), [[21, "explicit", false, []]])
  assert.deepEqual(callers(early), [[22, "explicit", false, []]])
  assert.deepEqual(callers(plain), [[23, "explicit", false, []]])
  assert.equal(plain.guard, null)
  assert.equal(shadow.prop, null)
  assert.deepEqual(scan({ changedSources: new Map() }, tools), [])

  // The declaration and its consumer may share a file. A line can touch
  // multiple properties, so the opposite snapshot can compare fingerprints.
  const local = `const palette = { primary: "blue", secondary: "red" } as const
export function Card({active = false}) {
  if (active) return <View color={palette.primary}/>
  return <View color={palette.secondary}/>
}
export const Parent = () => <><Card active/><Card/></>`
  put("same.tsx", local, [1])
  const same = context({ root, files: files.slice(-1) }, "repo")
  const [first, second] = scan(same, scanner(same))
  assert.equal(first.ownerChanged, false)
  assert.equal(first.prop, "active")
  assert.equal(first.callers.length, 1)
  assert.equal(second.field, "secondary")
  assert.deepEqual(first.changedLines, [1])
  assert.deepEqual(second.changedLines, [1])
  assert.notEqual(first.fingerprint, second.fingerprint)
  console.log("OK")
} finally {
  fs.rmSync(root, {recursive:true, force:true})
}
