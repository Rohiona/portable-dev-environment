"use strict"

// Everything from the review tree runs in QuickJS. The only host operation
// exposed to its bootstrap is a narrow, size-limited JSON DOM/URL protocol.
const path = require("node:path")
const { loadRuntime } = require("./ui-runtime.cjs")
const ts = require("typescript")
const { Scope } = require("quickjs-emscripten-core")
const { check, main, quickJS, resolver, record } = require("./probe.cjs")
const browser = require("./ui-browser.cjs")
const dom = require("./ui-dom.cjs")
const own = (o, key) => Object.hasOwn(o,key)
const ident = name => typeof name==="string" && /^[$_a-zA-Z][\w$]*$/.test(name)
const quote = x => JSON.stringify(x)

function graph(input) {
  const {entry, symbol="default", files, mocks={}, handlers=[], readers=[]}=input
  const {needed,lookup}=resolver(input)
  const modules=new Map(),edges=new Map(),used=new Set()
  const consumers=new Set([entry])
  const builtins=new Map()
  for(const [name,global,ids] of [
    ["react","React","useState useEffect useLayoutEffect useRef useMemo useCallback useReducer useContext useId useTransition useSyncExternalStore useDeferredValue useInsertionEffect useImperativeHandle useDebugValue startTransition Children Component PureComponent StrictMode Suspense Fragment createContext createRef createElement cloneElement forwardRef memo lazy isValidElement"],
    ["react-dom","ReactDOM","flushSync createPortal"],
  ]) {
    const id=":builtin"+builtins.size
    builtins.set(name,id)
    modules.set(id,"const R=globalThis."+global+";export default R;export const {"+ids.split(" ").join(",")+"}=R;")
  }
  const mockKeys=Object.keys(mocks)
  check(mockKeys.length<=64 && !mockKeys.some(x=>builtins.has(x)), "invalid mocks")
  for(const [index,key] of mockKeys.entries()){
    const mock=mocks[key]
    check(record(mock) && Object.keys(mock).length<=64,"invalid mock")
    const id=":stub"+index
    builtins.set(key,id)
    const lines=['import {make} from ":factory"']
    for(const [i,[name,def]] of Object.entries(mock).entries()){
      check(ident(name) && record(def) && !["constructor","__proto__","prototype"].includes(name),"invalid mock export")
      check(["value","return","request","stringify","children","error","throw","search","path"].includes(def.kind),"invalid mock kind")
      const encoded=quote([key,name,def])
      lines.push('const m'+i+'=make('+quote(encoded)+'); export {m'+i+' as '+name+'}')
    }
    modules.set(id,lines.join(";\n"));edges.set(id,new Map([[":factory",":factory"]]))
  }
  modules.set(":factory","export const make=globalThis.__uiMake;delete globalThis.__uiMake;")
  const roots=new Map([[":factory",":factory"]])
  const imports=['import ":factory";']
  for(const [i,{file,name}] of [{file:entry,name:symbol},...handlers,...readers].entries()){
    check(ident(name) && own(files,file),"invalid entry")
    roots.set(":file"+i,file)
    imports.push('import { '+name+' as f'+i+' } from ":file'+i+'";')
  }
  const targets = [{file:entry,name:symbol},...handlers,...readers]
  function compile(file) {
    if(modules.has(file))return
    check(!file.startsWith(":") && !file.endsWith(".d.ts"),"unsupported source")
    const out=ts.transpileModule(files[file],{
      fileName:"input"+path.extname(file).replace(/^\.c/,"."),
      compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext,jsx:ts.JsxEmit.React},
      reportDiagnostics:true,
    })
    check(!out.diagnostics.length && !out.outputText.includes("\0"),"transpile failed")
    modules.set(file,out.outputText)
    const links=new Map()
    edges.set(file,links)
    const source=ts.createSourceFile("input.js",out.outputText,ts.ScriptTarget.Latest)
    function visit(n) {
      if (ts.isIdentifier(n) && (n.text==="React" || n.text==="ReactDOM")) consumers.add(file)
      check(n.kind!==ts.SyntaxKind.ImportKeyword && !ts.isMetaProperty(n) &&
        !(ts.isCallExpression(n) && n.expression.text==="require"),"unsupported module access")
      ts.forEachChild(n,visit)
    }
    visit(source)
    for (const s of source.statements){
      if(!s.moduleSpecifier)continue
      const name=s.moduleSpecifier.text
      if (name==="react" || name==="react-dom") consumers.add(file)
      if(builtins.has(name)){
        if(own(mocks,name))used.add(name)
        links.set(name,builtins.get(name));continue
      }
      const dep=lookup(file,name)
      if(!dep && needed.size)continue
      check(dep,"missing dependency")
      links.set(name,dep)
      if(own(files,dep))compile(dep)
      else needed.add(dep)
    }
  }
  for(const file of roots.values())compile(file)
  if(needed.size)return {needed:[...needed]}
  const bundle=imports.join("\n")+"\nexport default ["+targets.map((_,i)=>"f"+i).join(",")+"];"
  edges.set(":root",roots)
  return {modules,edges,bundle,mocked:[...used],consumers:[...consumers]}
}

// Created inside the guest. Keep control functions away from product modules.
function bootstrap(send, browser, dom, config) {
  const parse=JSON.parse, stringify=JSON.stringify
  const bridge=(op,arg)=>parse(send(op,stringify(arg)))
  const { initial,steps, ...rest }=config.scenario
  const web=browser(bridge,initial||{})
  const view=dom(bridge)
  const jobs=[],logs=[],calls=[]
  const log=level=>(...args)=>{
    if(logs.length>80)throw Error("too many logs")
    logs.push({level,text:args.map(x=>String(x)).join(" ").slice(0,500)})
  }
  globalThis.console=Object.freeze({log:log("log"),warn:log("warn"),error:log("error"),info:log("info"),debug:log("debug")})
  globalThis.setImmediate=fn=>{if(jobs.length>100)throw Error("too many jobs");jobs.push(fn)}
  globalThis.__uiMake=encoded=>{
    const [mod,name,def]=parse(encoded)
    if(def.kind==="value")return def.value
    if(def.kind==="error")return class extends Error {}
    if(def.kind==="children")return props=>props.children??null
    if(def.kind==="search")return ()=>new URLSearchParams(location.search)
    if(def.kind==="path")return ()=>location.pathname
    return (...args)=>{
      if(calls.length>300)throw Error("too many calls")
      calls.push({module:mod,name})
      if(def.kind==="request")return web.request(args[0],args[1],"json")
      if(def.kind==="throw")throw Error("simulated failure")
      if(def.kind==="stringify")return stringify(args[0])
      if(Object.hasOwn(def,"when") && stringify(args[0])!==stringify(def.when))return def.otherwise??null
      return def.value
    }
  }
  let root, functions
  const h=(...args)=>React.createElement(...args)
  const constants=new WeakMap()
  function expand(obj){
    if(obj && typeof obj==="object"){
      if(constants.has(obj))return constants.get(obj)
      if(!stringify(obj).includes('"$location"')){
        constants.set(obj,obj)
        return obj
      }
      if(Object.keys(obj).length===1 && obj.$location) {
        if(!["pathname","search","href","hash"].includes(obj.$location))throw Error()
        return location[obj.$location]
      }
      if(Array.isArray(obj))return obj.map(expand)
      return Object.fromEntries(Object.entries(obj).map(([k,v])=>[k,expand(v)]))
    }
    return obj
  }
  const redraw=()=>{
    const records=rest.instances || [rest.props||{}]
    const components=records.map((props,i)=>h(functions[0],{...expand(props),key:(rest.remountOnPath?location.pathname:"")+"#"+i}))
    const buttons=config.handlers.map((s,i)=>h("button",{key:"control"+i,id:s.id,
      onClick:()=>functions[i+1](...expand(s.args||[]))},s.label||""))
    root.render(h(React.Fragment,null,...components,...buttons))
  }
  return {
    start(fns){
      functions=fns
      root=ReactDOM.createRoot(view.root)
      ReactDOM.flushSync(redraw)
    },
    flush(){
      const job=jobs.shift()
      if(job)job()
      return !!job
    },
    step(encoded){
      const action=parse(encoded)
      ReactDOM.flushSync(()=>{
        switch(action.op){
          case "click":case "input":view.dispatch(action.event);break
          case "navigate":{
            let url=action.url
            if(action.reader!==undefined){
              const reader=config.readers[action.reader]
              const value=functions[1+config.handlers.length+action.reader](...expand(reader.args||[]))
              const tail=action.field===undefined?value:value[action.field]
              if(typeof tail!=="string")throw Error("invalid navigation result")
              url+=tail
            }
            web.move(url,!!action.replace);break
          }
          case "back":case "forward":if(!web.go(action.op==="back"?-1:1))throw Error("history");break
          case "tick":web.tick(action.ms);break
          case "clearAlerts":web.clearAlerts();break
          case "resolve":case "reject":
            if(!web.settle(action.index,action.op==="resolve",action.value,action.status))throw Error("missing request")
            break
          case "position":web.position(action.value);break
          case "render":if(action.props)rest.props=action.props;break
          default:throw Error("unknown step")
        }
      })
    },
    redraw(){ReactDOM.flushSync(redraw)},
    snapshot(){
      const readings=config.readers.map((s,i)=>functions[i+1+config.handlers.length](...expand(s.args||[])))
      return stringify({...web.snapshot(),logs,calls,readings})
    },
    close(){ReactDOM.flushSync(()=>root.unmount());return stringify(logs)}
  }
}

function scene(qjs,input,linked,scenario,runtime) {
  const ui=dom.host()
  try {
    return Scope.withScope(scope=>{
      const deadline=performance.now()+3500
      const rt=scope.manage(qjs.newRuntime({memoryLimitBytes:96*1024*1024,maxStackSizeBytes:1024*1024,
        interruptHandler:()=>performance.now()>=deadline}))
      const vm=scope.manage(rt.newContext())
      function take(r,why){
        if(r.error){
          scope.manage(r.error)
          check(false,why)
        }
        return scope.manage(r.value)
      }
      let failed=false
      const send=scope.manage(vm.newFunction("exchange",(op,data)=>{
        try{
          check(vm.typeof(op)==="string" && vm.typeof(data)==="string")
          return vm.newString(ui.bridge(vm.getString(op),vm.getString(data)))
        }catch{failed=true;return vm.newString("null")}
      }))
      const setup=take(vm.evalCode("("+bootstrap.toString()+")"),"invalid bootstrap")
      const web=take(vm.evalCode("("+browser.toString()+")"),"invalid browser")
      const nodes=take(vm.evalCode("("+dom.guest.toString()+")"),"invalid DOM")
      const config=take(vm.evalCode("JSON.parse("+quote(quote({scenario,handlers:input.handlers||[],readers:input.readers||[]}))+")"),"invalid configuration")
      const controls=take(vm.callFunction(setup,vm.undefined,send,web,nodes,config),"browser initialization failed")
      for (const name of ["react","react-dom"])take(vm.evalCode(runtime.sources[name],name+".js"),"React not available")
      const versions=take(vm.evalCode("React.version + '/' + ReactDOM.version"),"React version unavailable")
      check(vm.getString(versions)===runtime.versions.react+"/"+runtime.versions["react-dom"],
            "実行中の React の版が一致しません。")
      take(vm.evalCode(`for(const fn of [function(){},async function(){},function*(){},async function*(){}])
        Object.defineProperty(Object.getPrototypeOf(fn),"constructor",{value:undefined,writable:false,configurable:false})
        delete globalThis.eval; delete globalThis.Function; delete globalThis.Atomics; delete globalThis.SharedArrayBuffer`),"bootstrap failed")
      function call(method,...args){
        const func=scope.manage(vm.getProp(controls,method))
        return take(vm.callFunction(func,controls,...args),"UI "+method+" failed at "+frameNo)
      }
      function drain(){
        for(let i=0;i<100;i++){
          const result=rt.executePendingJobs(256)
          if(result.error){scope.manage(result.error);check(false,"task failed")}
          check(!rt.hasPendingJob() && performance.now()<deadline && !failed,"pending task or DOM error")
          const active=call("flush")
          if(!vm.eq(active,vm.true) && !rt.hasPendingJob())return
        }
        check(false,"too many scheduled tasks")
      }
      const loaded=[]
      const denied={error:new Error("unknown module")}
      rt.setModuleLoader(id=>{
        if(own(input.files,id))loaded.push(id)
        return linked.modules.get(id)??denied
      },(base,name)=>linked.edges.get(base)?.get(name)??denied)
      const mod=take(vm.evalCode(linked.bundle,":root",{type:"module"}),"UI module failed")
      rt.removeModuleLoader()
      const exports=scope.manage(vm.getProp(mod,"default"))
      let frameNo=0
      call("start",exports)
      const frames=[]
      for(const step of [null,...scenario.steps]){
        if(step){
          frameNo++
          const action={...step}
          if(["click","input"].includes(step.op)){
            try {action.event=ui.dispatch(step,scenario.hidden)}catch{check(false,"missing or invalid event target")}
          }
          call("step",scope.manage(vm.newString(quote(action))))
        }
        drain()
        if(step && (scenario.refresh || ["navigate","back","forward","render"].includes(step.op))){
          call("redraw");drain()
        }
        const frame=JSON.parse(vm.getString(call("snapshot")))
        check(!failed && !frame.unsupported.length,"unsupported browser behavior")
        frames.push({...frame,...ui.snapshot(scenario.hidden)})
      }
      const logs=JSON.parse(vm.getString(call("close")))
      drain()
      check(!failed && logs.length===frames.at(-1).logs.length,"unmount failed or emitted diagnostics")
      return {frames,loaded,mocked:linked.mocked}
    })
  }finally{ui.close()}
}

async function probe(input){
  const linked=graph(input)
  if(linked.needed)return linked
  if(input.inspectReact)return {consumers:linked.consumers}
  const runtime=loadRuntime(input.reactVersion)
  const qjs=await quickJS()
  const results=input.cases.map(c=>scene(qjs,input,linked,c.args[0],runtime))
  return {runtime:"quickjs-react-jsdom",results,versions:runtime.versions,consumers:linked.consumers}
}
main(probe)
