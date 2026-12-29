"use strict"

// Everything from the review tree runs in QuickJS. The only host operation
// exposed to its bootstrap is a narrow, size-limited JSON DOM/URL protocol.
const path = require("node:path")
const { loadRuntime } = require("./ui-runtime.cjs")
const ts = require("typescript")
const { Scope } = require("quickjs-emscripten-core")
const { check, main, quickJS, resolver, record, bindings, unresolved, clip } = require("./probe.cjs")
const browser = require("./ui-browser.cjs")
const dom = require("./ui-dom.cjs")
const own = (o, key) => Object.hasOwn(o,key)
const ident = name => typeof name==="string" && /^[$_a-zA-Z][\w$]*$/.test(name)
const quote = x => JSON.stringify(x)

// Only explicit members are definitions. Never traverse a literal value as a
// mock, even if it contains a field named "kind". Paths must be unambiguous.
const safeName = name => ident(name) && !["constructor","__proto__","prototype"].includes(name)
const leafKinds = new Set(["value","return","request","stringify","children","error","throw","search","path"])
function validateMock(name, def, budget, depth=0) {
  check(safeName(name) && record(def),"invalid mock export")
  check(depth<=4 && --budget.left>=0,"mock tree too large")
  if(def.kind==="object" || def.kind==="factory"){
    check(Object.keys(def).length===2 && record(def.members),"invalid mock members")
    const children=Object.entries(def.members)
    check(children.length>0 && children.length<=64,"invalid mock member count")
    for(const [key,child] of children)validateMock(key,child,budget,depth+1)
  }else if(def.kind==="prop"){
    check(Object.keys(def).length===2 && safeName(def.key),"invalid mock prop")
  }else if(def.kind==="identity" || def.kind==="deferred"){
    check(Object.keys(def).length===1,"invalid mock options")
  }else{
    check(leafKinds.has(def.kind) && Object.keys(def).every(k=>["kind","value","when","otherwise"].includes(k)),
      "invalid mock kind")
  }
}

function graph(input) {
  const {entry, symbol="default", files, mocks={}, handlers=[], readers=[]}=input
  const {needed,lookup}=resolver(input)
  const modules=new Map(),edges=new Map(),used=new Set()
  const consumers=new Set([entry])
  const builtins=new Map()
  // Internal module IDs mean nothing to the caller. Keep the name each one stands for.
  const labels=new Map(), missing=unresolved(), incomplete=unresolved()
  for(const [name,global,ids] of [
    ["react","React","useState useEffect useLayoutEffect useRef useMemo useCallback useReducer useContext useId useTransition useSyncExternalStore useDeferredValue useInsertionEffect useImperativeHandle useDebugValue startTransition Children Component PureComponent StrictMode Suspense Fragment createContext createRef createElement cloneElement forwardRef memo lazy isValidElement"],
    ["react-dom","ReactDOM","flushSync createPortal"],
  ]) {
    const id=":builtin"+builtins.size
    builtins.set(name,id)
    labels.set(id,name)
    modules.set(id,"const R=globalThis."+global+";export default R;export const {"+ids.split(" ").join(",")+"}=R;")
  }
  const mockKeys=Object.keys(mocks)
  check(mockKeys.length<=64 && !mockKeys.some(x=>builtins.has(x)), "invalid mocks")
  for(const [index,key] of mockKeys.entries()){
    const mock=mocks[key]
    check(record(mock) && Object.keys(mock).length<=64,"invalid mock")
    const id=":stub"+index
    builtins.set(key,id)
    labels.set(id,"mock "+key)
    const lines=['import {make} from ":factory"']
    const budget={left:256}
    for(const [i,[name,def]] of Object.entries(mock).entries()){
      validateMock(name,def,budget)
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
        if(own(mocks,name)){
          used.add(name)
          // A mock must define every name imported from it, or the whole graph fails to link.
          const absent=bindings(s).filter(x=>x!=="*" && !own(mocks[name],x))
          if(absent.length)incomplete.add(file,name,absent)
        }
        links.set(name,builtins.get(name));continue
      }
      const dep=lookup(file,name)
      if(!dep){missing.add(file,name,bindings(s));continue}
      links.set(name,dep)
      if(own(files,dep))compile(dep)
      else needed.add(dep)
    }
  }
  for(const file of roots.values())compile(file)
  // How much each direct import of the entry pulls in so far. When the graph outgrows
  // the limits, this shows which import to replace with a mock.
  function fanout(){
    const rows=[]
    for(const [name,dep] of edges.get(entry)??[]){
      if(dep.startsWith(":"))continue
      const seen=new Set([dep]),queue=[dep]
      while(queue.length){
        for(const next of edges.get(queue.pop())?.values()??[])
          if(!next.startsWith(":") && !seen.has(next)){seen.add(next);queue.push(next)}
      }
      rows.push({name:clip(name),files:seen.size})
    }
    return rows.sort((a,b)=>b.files-a.files).slice(0,8)
  }
  if(needed.size)return {needed:[...needed],fanout:fanout()}
  check(!missing.size,"missing dependency",{missing:missing.list()})
  check(!incomplete.size,"incomplete mock",{incomplete:incomplete.list()})
  const bundle=imports.join("\n")+"\nexport default ["+targets.map((_,i)=>"f"+i).join(",")+"];"
  edges.set(":root",roots)
  return {modules,edges,bundle,mocked:[...used],consumers:[...consumers],labels}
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
  // Build all functions inside QuickJS. The JSON boundary never carries
  // executable source or host functions. Methods keep their identity on render.
  function make(mod,name,def){
    let members
    if(def.kind==="object" || def.kind==="factory"){
      members=Object.fromEntries(Object.entries(def.members).map(([key,child])=>
        [key,make(mod,name+"."+key,child)]))
      if(def.kind==="object")return members
    }
    if(def.kind==="value")return def.value
    if(def.kind==="error")return class extends Error {}
    if(def.kind==="children")return props=>props.children??null
    if(def.kind==="search")return ()=>new URLSearchParams(location.search)
    if(def.kind==="path")return ()=>location.pathname
    return (...args)=>{
      if(calls.length>300)throw Error("too many calls")
      calls.push({module:mod,name})
      if(def.kind==="factory")return {...members}
      if(def.kind==="identity")return args[0]
      if(def.kind==="prop"){
        if(args[0]==null || !Object.hasOwn(args[0],def.key))throw Error("missing mock prop: "+def.key)
        return args[0][def.key]
      }
      if(def.kind==="request")return web.request(args[0],args[1],"json")
      if(def.kind==="deferred")return web.defer(mod,name)
      if(def.kind==="throw")throw Error("simulated failure")
      if(def.kind==="stringify")return stringify(args[0])
      if(Object.hasOwn(def,"when") && stringify(args[0])!==stringify(def.when))return def.otherwise??null
      return def.value
    }
  }
  globalThis.__uiMake=encoded=>make(...parse(encoded))
  let root, functions
  const h=(...args)=>React.createElement(...args)
  // Record only explicitly tagged props, inside the guest. Keep the function
  // stable across renders, and the arguments as they were at call time.
  const callbacks=Object.create(null), recorders=new Map()
  let recorded=0, units=0, invalidRecording=false
  function recorder(id){
    if(typeof id!=="string" || !/^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/.test(id) ||
        ["constructor","prototype"].includes(id))throw Error("invalid callback name")
    if(!recorders.has(id)){
      if(recorders.size>=32)throw Error("too many callbacks")
      const rows=callbacks[id]=[]
      recorders.set(id,(...args)=>{
        try{
          const encoded=stringify(args,(_,v)=>{
            if(["function","symbol","undefined","bigint"].includes(typeof v) ||
                (typeof v==="number" && !Number.isFinite(v)))throw Error("non-JSON callback argument")
            return v
          })
          if(++recorded>256 || (units+=encoded.length)>32768)throw Error("callback record limit")
          rows.push(parse(encoded))
        }catch(e){
          invalidRecording=true
          throw e
        }
      })
    }
    return recorders.get(id)
  }
  const constants=new WeakMap()
  function expand(obj,props=false){
    if(obj && typeof obj==="object"){
      if(constants.has(obj))return constants.get(obj)
      const encoded=stringify(obj)
      if(!encoded.includes('"$location"') && !(props && encoded.includes('"$callback"'))){
        constants.set(obj,obj)
        return obj
      }
      if(props && Object.hasOwn(obj,"$callback")){
        if(Object.keys(obj).length!==1)throw Error("invalid callback marker")
        return recorder(obj.$callback)
      }
      if(Object.keys(obj).length===1 && obj.$location) {
        if(!["pathname","search","href","hash"].includes(obj.$location))throw Error()
        return location[obj.$location]
      }
      const result=Array.isArray(obj)?obj.map(v=>expand(v,props)):
        Object.fromEntries(Object.entries(obj).map(([k,v])=>[k,expand(v,props)]))
      if(!encoded.includes('"$location"'))constants.set(obj,result)
      return result
    }
    return obj
  }
  const redraw=()=>{
    const records=rest.instances || [rest.props||{}]
    const components=records.map((props,i)=>h(functions[0],{...expand(props,true),key:(rest.remountOnPath?location.pathname:"")+"#"+i}))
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
          case "click":case "input":case "files":view.dispatch(action.event);break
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
          case "resolveMock":case "rejectMock":
            if(!web.settleMock(action.index,action.op==="resolveMock",action.value))throw Error("missing deferred mock")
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
      if(invalidRecording)throw Error("callback arguments could not be recorded")
      return stringify({...web.snapshot(),logs,calls,readings,callbacks})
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
      // What the guest threw, as data: its name and message, and the statement of
      // the reviewed file it came from. Emitted line numbers differ from the source,
      // so quote the statement instead of a number.
      function describe(error){
        let raw
        try{raw=vm.dump(error)}catch{return undefined}
        if(!record(raw))return {message:clip(raw,300)}
        const name=id=>linked.labels.get(id)??id
        const message=clip(raw.message??"",300).replace(/:(?:stub|builtin)\d+/g,name)
        const detail={name:clip(raw.name??"Error",40),message}
        for(const line of String(raw.stack??"").split("\n").slice(0,40)){
          const at=/\(([^()]+):(\d+):\d+\)\s*$/.exec(line)
          if(!at || !own(input.files,at[1]))continue
          const text=linked.modules.get(at[1])?.split("\n")[at[2]-1]
          detail.at={file:clip(at[1]),code:clip(text??"",160)}
          break
        }
        return detail
      }
      function take(r,why){
        if(r.error){
          const detail=describe(r.error)
          scope.manage(r.error)
          check(false,why,detail && {thrown:detail})
        }
        return scope.manage(r.value)
      }
      let failed=false, refused
      const send=scope.manage(vm.newFunction("exchange",(op,data)=>{
        try{
          check(vm.typeof(op)==="string" && vm.typeof(data)==="string")
          return vm.newString(ui.bridge(vm.getString(op),vm.getString(data)))
        }catch(e){
          // The first refused DOM operation explains every later symptom.
          failed=true;refused??={op:clip(vm.typeof(op)==="string"?vm.getString(op):"",24),reason:clip(e?.message??"",120)}
          return vm.newString("null")
        }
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
          check(!failed,"pending task or DOM error",{dom:refused})
          check(!rt.hasPendingJob() && performance.now()<deadline,"pending task or DOM error")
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
          if(["click","input","files"].includes(step.op)){
            try {action.event=ui.dispatch(step,scenario.hidden)}
            catch(e){check(false,"missing or invalid event target",{target:{selector:clip(step.selector,160),reason:clip(e?.message??"",120)}})}
          }
          call("step",scope.manage(vm.newString(quote(action))))
        }
        drain()
        if(step && (scenario.refresh || ["navigate","back","forward","render"].includes(step.op))){
          call("redraw");drain()
        }
        const frame=JSON.parse(vm.getString(call("snapshot")))
        check(!failed && !frame.unsupported.length,"unsupported browser behavior",
          {dom:refused,unsupported:frame.unsupported.slice(0,8).map(x=>clip(x,60))})
        frames.push({...frame,...ui.snapshot(scenario.hidden)})
      }
      const logs=JSON.parse(vm.getString(call("close")))
      drain()
      check(!failed && logs.length===frames.at(-1).logs.length,"unmount failed or emitted diagnostics",
        {dom:refused,logs:logs.slice(frames.at(-1).logs.length,frames.at(-1).logs.length+3).map(x=>clip(x?.text,200))})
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
