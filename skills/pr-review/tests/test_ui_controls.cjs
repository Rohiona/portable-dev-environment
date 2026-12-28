"use strict"

// Regression pairs for list state, history, request order and availability.
// All examples and inputs are synthetic and use only the application-free guest.
const { spawnSync } = require("node:child_process")
const path = require("node:path")
const assert = require("node:assert/strict")
const worker = path.resolve(__dirname,"../scripts/engine/ui-probe.cjs")
const entry="panel.tsx"
function request(code,scenes,config={}) {
  const files={ [entry]:code,...config.files }
  const input={reactVersion:"18.3.1",...config,entry,files,cases:scenes.map(scene=>({args:[scene]}))}
  const res=spawnSync(process.execPath,["--no-warnings",worker],{
    input:JSON.stringify(input),encoding:"utf8",timeout:10000,
    env:{SYNTHETIC_PRIVATE:"not visible inside the component"},
  })
  assert.equal(res.status,0,res.stderr)
  assert.equal(res.stderr,"")
  assert(!res.stdout.includes("not visible inside the component"))
  return JSON.parse(res.stdout)
}
const cases = []
const action = {op:"click",selector:"#go"}
const source = [
  'import {useState,useEffect} from "react"',
  'import {load} from "transport"',
  'export default function Panel({label,route}){',
  ' const [title,set] = useState("initial")',
  ' useEffect(()=>{',
  '   const ac=new AbortController()',
  '   load("/items"+route+"?name="+label,{signal:ac.signal}).then(set).catch(()=>{',
  '      if (!ac.signal.aborted) {set("failed");alert(label)}',
  '   })',
  '   return ()=>ac.abort()',
  ' },[label,route])',
  ' return <p>{title}</p>',
  '}',
].join("\n")
const props=label=>({label,route:{$location:"pathname"}})
const page={initial:{url:"/alpha"},props:props("L")}
const next={op:"navigate",url:"/beta"}
const back={op:"back"}
const done=index=>({op:"resolve",index,value:"ok"})
const failure=index=>({op:"reject",index})
const requests={mocks:{transport:{load:{kind:"request"}}}}
for (const [steps, states, alerts] of [
  [[failure(0)], ["fail"],["L"]],
  [[failure(0),next,done(1),back,failure(2)], ["fail","ok","fail"],["L","L"]],
  [[done(0),next,done(1),back,failure(2)], ["ok","ok","fail"],["L"]],
]) cases.push([{...page,steps},states,alerts])
cases.push([{initial:page.initial,instances:[props("L"),props("R")],steps:[failure(1),next,done(3),done(2)]},
            ["abort","fail","ok","ok"],["R"]])
const a=request(source,cases.map(c=>c[0]),requests)
assert(a.ok,a.error)
a.results.forEach(({frames},i)=>{
  const last=frames.at(-1)
  assert.deepEqual(last.requests.map(r=>r.status),cases[i][1])
  assert.deepEqual(last.alerts,cases[i][2])
})
const routes=[
  'import {useState} from "react"',
  'let cache = ""',
  'export default function Panel(){',
  ' const [text,set]=useState(cache||"idle")',
  ' function run(){',
  '   if(cache) return set(cache)',
  '   set("waiting");navigator.geolocation.getCurrentPosition(p=>{cache="ready";set(cache)},()=>set("unavailable"))',
  ' }',
  ' return <button id="go" onClick={run}>{text}</button>',
  '}',
].join("\n")
const ok={latitude:4,longitude:5}
const sequence=[
  [[action,next,action],null,"unavailable",2],
  [[next],null,"idle",0],
  [[action,next,back],null,"idle",1],
  [[action,next],ok,"ready",1],
  [[action,next,action],ok,"ready",1],
].map(([steps,position,text,count])=>[{...page,steps,initial:{...page.initial,position},remountOnPath:true},text,count])
const b=request(routes,sequence.map(c=>c[0]))
assert(b.ok,b.error)
b.results.forEach(({frames},i)=>{
  const last=frames.at(-1)
  assert.equal(last.text,sequence[i][1])
  assert.equal(last.positions.length,sequence[i][2])
})
const stepper=[
  'export function step(){const q = new URL(location.href);q.searchParams.delete("offset");history.pushState(null,"",q.href)}',
].join("\n")
const opts={handlers:[{id:"go",file:"step.ts",name:"step"}],files:{"step.ts":stepper}}
const c=request('export default function P({kind}){return <em>{kind+location.search}</em>}',
  [["plain","/items?offset=4"],["custom","/items?offset=7"],["plain","/items"]].map(([kind,url])=>({
    initial:{url},props:{kind},steps:[action],refresh:true,
  })),opts)
assert(c.ok,c.error)
assert.deepEqual(c.results.map(x=>x.frames.at(-1).url),["/items","/items","/items"])
assert.deepEqual(c.results.map(x=>x.frames.at(-1).text),["plain","custom","plain"])
console.log("OK 12 synthetic interaction cases")

function reject(code,steps=[],extras={}) {
  const result=request(code,[{steps}],extras)
  assert.equal(result.ok,false)
}
reject("import f from 'node:fs';export default function X(){return f.readFileSync('file')}")
reject("export default function X(){return <iframe />}")
reject("export default function X(){return <button id='go' hidden>hidden</button>}",[action])
reject("export default function X(){return <p>ok</p>}",[action])
reject("export default function X(){return <p>ok</p>}",[done(0)])
const denied=request("export default function X(){return <p>{[typeof process,typeof require,typeof eval,typeof Function].join(',')}</p>}",[{steps:[]}])
assert(denied.ok,denied.error)
assert.equal(denied.results[0].frames[0].text,"undefined,undefined,undefined,undefined")
console.log("OK guest isolation and incomplete actions")
