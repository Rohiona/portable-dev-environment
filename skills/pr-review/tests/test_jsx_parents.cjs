"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const ts = require("typescript")
const { context, walk } = require("../scripts/engine/impact/context.cjs")
const { traceParents } = require("../scripts/engine/impact/parents.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "review-parents-"))
const components = `
export const Frame = ({children, ...props}) => <Middle {...props}/>
const Middle = ({...rest}) => <Button {...rest}/>
function Button({reset: clear, enabled, busy}) {
  if (busy) return null
  return <button onClick={() => enabled && clear?.(0)}/>
}
export const Replaced = ({...rest}) => <Button {...rest} reset={null}/>
export const Spread = ({...rest}) => <Button {...rest} {...extras}/>
export const Cycle = ({...rest}) => <Cycle {...rest}/>
export const Input = ({save}) => <input/>
`

const cases = {
  direct: "<Frame reset={write}><Input save={write}/></Frame>",
  alias: "<Frame reset={again}> {/* comment */} <Input save={v => write(v)}/></Frame>",
  nested: "<div><Frame {...more} reset={write}><Input save={write}/></Frame></div>",
  sibling: "<Frame reset={write}><Input save={write}/><i/></Frame>",
  text: "<Frame reset={write}>label<Input save={write}/></Frame>",
  branch: "<Frame reset={write}>{ok ? <Input save={write}/> : null}</Frame>",
  map: "<Frame reset={write}>{list.map(x => <Input save={write}/>)}</Frame>",
  fragment: "<Frame reset={write}><><Input save={write}/></></Frame>",
  shadow: "<Frame reset={write}><Input save={write => write(1)}/></Frame>",
  different: "<Frame reset={write}><Input save={other}/></Frame>",
  lambda: "<Frame reset={write}><Input save={() => () => write()}/></Frame>",
  after: "<Frame reset={write} {...more}><Input save={write}/></Frame>",
  duplicate: "<Frame reset={write}><Input save={write} save={other}/></Frame>",
  overridden: "<Replaced reset={write}><Input save={write}/></Replaced>",
  spread: "<Spread reset={write}><Input save={write}/></Spread>",
  cycle: "<Cycle reset={write}><Input save={write}/></Cycle>",
  long: "<Frame reset={long}><Input save={long}/></Frame>",
}
const program = `import {Frame, Input, Replaced, Spread, Cycle} from "./parts"
const write = value => save(value), again = write, other = value => save(value)
const long = () => "${"😀".repeat(400)}"
${Object.values(cases).map((jsx, i) => "const example" + i + " = " + jsx).join("\n")}`

function elements(ctx, file, tag) {
  const sf = ctx.program.getSourceFile(path.join(root, ctx.side, file))
  const found = []
  walk(sf, (n) => {
    if (ts.isJsxSelfClosingElement(n) && n.tagName.getText() === tag) found.push(n)
  })
  return found
}

try {
  for (const side of ["before", "repo"]) {
    const dir = path.join(root, side)
    fs.mkdirSync(dir)
    fs.writeFileSync(path.join(dir, "parts.tsx"), components)
    fs.writeFileSync(path.join(dir, "page.tsx"), program)
    fs.writeFileSync(path.join(dir, "broken.tsx"), "const x = <Input/>; const missing =")
    fs.writeFileSync(path.join(dir, "deep.tsx"), "<div>".repeat(130) + "<Input/>" + "</div>".repeat(130))
  }
  const spec = { root, files: [] } // Reference sites need not be on changed lines.
  const ctx = context(spec, "repo")
  const inputs = elements(ctx, "page.tsx", "Input")
  assert.equal(inputs.length, Object.keys(cases).length)
  const selected = new Map(Object.keys(cases).map((id, i) => [id, inputs[i]]))
  selected.set("outer", selected.get("nested").parent)
  const tree = traceParents(ctx, selected)
  assert.deepEqual(traceParents(ctx, selected), tree)
  const node = (id) => tree.nodes[tree.locations[id]]
  assert.equal(node("nested").parent, tree.locations.outer)
  assert.equal(tree.nodes[node("outer").parent].tag, "div")
  assert.equal(node("outer").single, true)
  assert.equal(node("direct").start, program.indexOf("<Input"))
  assert.equal(program.slice(node("direct").start, node("direct").end), "<Input save={write}/>")
  assert.deepEqual(node("direct").handlers[0].declaration, { side: "repo", path: "page.tsx", line: 2, column: 7 })
  assert.equal(node("direct").handlers[0].endLine, 2)
  assert.equal(node("direct").handlers[0].definition, undefined)
  for (const id of ["direct", "alias", "nested"]) {
    const [proof] = node(id).related
    assert.equal(proof.parent.fn, "write")
    assert.equal(proof.parent.prop, "reset")
    assert.equal(proof.child.prop, "save")
    assert.equal(proof.child.mode, id === "alias" ? "call" : "value")
    assert.equal(proof.child.definition, "write = value => save(value)")
    assert.equal(proof.parent.supply, id === "alias" ? "reset={again}" : "reset={write}")
    const [trail] = proof.use
    assert.deepEqual(trail.map((hop) => hop.type), ["forward", "forward", "call"])
    assert.deepEqual(trail.at(-1).args, ["0"])
    assert.deepEqual(trail.at(-1).guards, ["enabled", "!(busy)"])
    assert.equal(trail.at(-1).at.path, "parts.tsx")
  }
  for (const id of ["sibling", "text", "branch", "map", "fragment"]) {
    assert.equal(node(id).single, false, id)
    assert.deepEqual(node(id).related, [], id)
  }
  for (const id of ["shadow", "different", "lambda", "after", "duplicate"]) {
    assert.equal(node(id).single, true, id)
    assert.deepEqual(node(id).related, [], id)
  }
  for (const id of ["overridden", "spread", "cycle"]) assert.deepEqual(node(id).related[0].use, [], id)
  const { definition, definitionTruncated } = node("long").related[0].child
  assert(definitionTruncated && definition.length <= 512 && definition.endsWith("…"))
  assert.equal(Buffer.from(definition).toString(), definition)
  const before = context(spec, "before")
  const peer = elements(before, "page.tsx", "Input")[0]
  const previous = traceParents(before, new Map([["peer", peer]]))
  assert.ok(node("direct").owner)
  assert.equal(previous.nodes[previous.locations.peer].owner, node("direct").owner)
  assert.deepEqual(traceParents(ctx, new Map()), { nodes: {}, locations: {} })
  const single = (value) => traceParents(ctx, new Map([["site", value]]))
  assert.throws(() => single(peer), /source/)
  assert.throws(() => single(null), /site/)
  assert.throws(() => single(elements(ctx, "broken.tsx", "Input")[0]), /source/)
  assert.throws(() => single(elements(ctx, "deep.tsx", "Input")[0]), /depth limit/)
  assert.throws(() => traceParents(ctx, new Map([["a", inputs[0]], ["b", inputs[0]]])), /Duplicate/)
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
