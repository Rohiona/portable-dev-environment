"use strict"
const assert = require("node:assert/strict")
const { probeFiles } = require("./observation-fixture.cjs")
const observe = require("../scripts/engine/parts/integration-observations.cjs")
const sources = {
  "model.ts": "export type Options = { enabled?: boolean }",
  "view.tsx": `import { Options } from "./model"
import { Action } from "./action"
export const View = ({ opt }: {opt: Options}) => <Action on={opt.enabled}/>`,
  "config.tsx": `import { Options } from "./model"
export function Settings(opt: Options) {
  return <input checked={opt.enabled ?? false} onChange={save}/>
}`,
  "action.tsx": `export function Action({ on, query }) {
  const run = async value => {
    const response = await fetch(\`https://outside.example.invalid/search?q=\${value}\`)
    return response.json()
  }
  useEffect(() => {
    if (!on) return
    run(query)
  }, [on,query])
  return null
}`,
}
const run = (edit={}, lines) => probeFiles(observe,{ ...sources, ...edit },lines)
const [q, policy] = run()
assert.deepEqual([q.kind, policy.kind], ["提供範囲", "接続先の運用"])
assert.doesNotMatch(JSON.stringify(run()), /outside|example.invalid/)
assert.match(q.ask, /提供範囲/)
assert.match(policy.ask, /暫定/)
const refs = q.sites.map(s=>s.ref).concat(q.peers)
for (const file of Object.keys(sources)) assert(refs.some(x => x.includes(file)))
for (const [file, from, to] of [
  ["model.ts", "boolean", "number"],
  ["config.tsx", "opt.enabled", "unrelated.enabled"],
  ["config.tsx", "onChange", "readOnly"],
  ["action.tsx", "https://outside.example.invalid", ""],
  ["action.tsx", "fetch(", "service.fetch("],
  ["action.tsx", "run(query)", "ignore(query)"],
  ["action.tsx", "if (!on)", "if (!other)"],
  ["action.tsx", "if (!on) return", "if (!on) doNothing()"],
  ["view.tsx", "on={opt.enabled}", "on={true}"],
  ["view.tsx", "on={opt.enabled}", "on={opt.enabled} {...more}"],
  ["view.tsx", "./action", "./another"],
]) assert.deepEqual(run({[file]:sources[file].replace(from,to)}), [], from)
assert.deepEqual(run({},{"action.tsx":[3]}),[])
assert.deepEqual(run({},{"config.tsx":[3]}),[])
assert.deepEqual(run({"config.tsx":sources["config.tsx"].replace('import { Options } from "./model"','type Options={ enabled?: boolean }')}),[])
// Earlier spreads cannot replace the explicit attribute that follows.
assert.equal(run({"view.tsx":sources["view.tsx"].replace("on={", "{...options} on={")}).length, 2)

const typed = `import {Options} from "./model"
import {Action} from "./action"
const View: Wrapper<{opt: Identity<Options>}> = ({opt}) => <Action on={opt.enabled} />`
assert.equal(run({"view.tsx":typed}).length, 2)
assert.deepEqual(run({"view.tsx":typed.replace("Identity<Options>", "Identity<Unknown>")}), [])
const two = sources["action.tsx"].replace("return response.json()", "await fetch('https://second.example.invalid/log'); return response.json()")
for (const item of run({"action.tsx":two})) {
  assert(item.sites.some(s => s.ref.endsWith("action.tsx:4")))
  assert.doesNotMatch(item.fact, /second|invalid/)
}
