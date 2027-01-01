"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { scanner } = require("../scripts/engine/impact/contract-ports.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "contract-ports-"))
try {
  const files = []
  const put = (name,text,changed) => {
    const file = path.join(root,"repo",name)
    fs.mkdirSync(path.dirname(file),{recursive:true})
    fs.writeFileSync(file,text)
    if (changed) files.push({path:name,repo:text.split("\n").map((_,i)=>i+1)})
  }
  put("components.tsx", `
  type P = { value: string, enabled?: boolean }
  export function Lost({value}: P) { return <button data-value={value}/> }
  export const Ok = ({enabled: flag}: P) => <button disabled={!flag}/>
  export const Forward = ({value,...rest}:P) => <button {...rest} />
  export const Index = (p:P) => <button disabled={p['enabled']} />
  export const Dynamic = (p:P) => <button disabled={p[key()]} />
  export const Shadow = ({enabled}:P) => [true].map(enabled => enabled)
  export function field({enabled: on}: P){ return !!on }
  export function first(x:number,y:number){ return x }
  `,true)
  put("use.tsx",`
    import {Lost as Changed,Ok,Forward,Index,Dynamic,Shadow,field,first} from "./components"
    function Form({v}: {v: boolean}) {
      field({enabled:v, value:"ok"})
      first(1,2)
      return <>
       <Changed enabled={v} value="ok"/>
       <Changed enabled={v} {...props}/>
       <Ok enabled={v}/><Forward enabled={v}/>
       <Index enabled={v}/><Dynamic enabled={v}/>
       <Shadow enabled={v}/>
      </>
    }
  `,false)
  put("ignored.test.tsx",'import {Ok} from "./components"; const a=<Ok enabled />',true)
  const { ports } = scanner(context({ root, files }, "repo"))
  const matches = (n,f) => ports.filter(p=>p.name===n && p.field===f)
  assert.deepEqual(matches("Changed","enabled").map(p=>p.state),["unread","unknown"])
  assert.equal(matches("Changed","value")[0].state,"read")
  assert.deepEqual(matches("Ok","enabled").map(p=>p.state),["read"])
  assert.equal(matches("Ok","enabled")[0].effects[0].field,"disabled")
  assert.equal(matches("Forward","enabled")[0].state,"unknown")
  assert.equal(matches("Index","enabled")[0].state,"read")
  assert.equal(matches("Dynamic","enabled")[0].state,"unknown")
  assert.equal(matches("Shadow","enabled")[0].state,"unread")
  assert.equal(matches("field","enabled")[0].state,"read")
  assert.deepEqual(matches("first",null).map(p=>p.state),["read","unread"])
  assert.ok(ports.every(p=>p.actual.file==="use.tsx"))
} finally {
  fs.rmSync(root,{recursive:true,force:true})
}
