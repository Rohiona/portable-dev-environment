"use strict"

// jsdom lives outside QuickJS. Only validated operations with numeric node IDs and
// primitives cross the boundary. Never return a jsdom, Node or browser handle.
const urlBridge = require("./ui-url.cjs")

function host() {
  const { JSDOM, VirtualConsole } = require("jsdom")
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", {
    url: "https://example.invalid/", virtualConsole: new VirtualConsole(),
  })
  const doc = dom.window.document
  const nodes = [doc, doc.documentElement, doc.body, doc.getElementById("root")]
  const ids = new Map(nodes.map((n,i)=>[n,i]))
  const get = n => {
    if (!Number.isInteger(n) || n < 0 || n >= nodes.length) throw Error("invalid node")
    return nodes[n]
  }
  const tags = new Set(("div span p section article aside nav header footer main h1 h2 h3 h4 h5 h6 " +
    "ul ol li a button label input textarea select option form fieldset legend br hr em strong b i small " +
    "table thead tbody tr th td pre code dl dt dd output time progress details summary " +
    "script svg path circle img title figure figcaption blockquote template").split(" "))
  let ops=0, bytes=0
  function text(x) {
    if (typeof x!=="string" || x.length>65536) throw Error("invalid DOM text")
    return x
  }
  function nodeOp(op,v) {
    if (++ops > 30000) throw Error("DOM operation limit")
    if (op==="url" || op==="params") return urlBridge(op,v)
    if (op==="element" || op==="text") {
      if(nodes.length>=3000 || (op==="element" && !tags.has(v))) throw Error("unsupported element")
      const node=op==="text"?doc.createTextNode(text(v)):doc.createElement(v)
      ids.set(node,nodes.length); nodes.push(node)
      return ids.get(node)
    }
    if(!Array.isArray(v))throw Error("invalid operation")
    const [id,key,val]=v, el=get(id)
    switch(op){
      case "insert": el.insertBefore(get(key),val===null?null:get(val)); break
      case "remove": el.removeChild(get(key)); break
      case "content": el.textContent=text(key); break
      case "set":
        if(!/^[a-z_][a-z0-9_:-]*$/i.test(text(key)) || /^(on|src|action|formaction|poster)/i.test(key)) break
        if(key==="style") break
        el.setAttribute(key,text(val));break
      case "unset": el.removeAttribute(text(key));break
      case "display":
        if(!["display","visibility"].includes(key)) throw Error("invalid style")
        el.style[key]=text(val);break
      case "prop":
        if(!["value","checked","selected","disabled"].includes(key) || !["string","boolean"].includes(typeof val))throw Error("invalid property")
        el[key]=val;break
      default:throw Error("unexpected DOM operation")
    }
    return null
  }
  function bridge(op,payload) {
    if ((bytes+=payload.length)>8*1024*1024 || payload.length>200000 || op.length>24) throw Error("bridge limit")
    return JSON.stringify(nodeOp(op,JSON.parse(payload)))
  }
  function select(selector) {
    if (typeof selector!=="string" || !selector || selector.length>160 ||
        !/^[a-zA-Z0-9.#_\- ="\[\]':]+$/.test(selector) || selector.includes(":"))throw Error("invalid selector")
    return [...nodes[3].querySelectorAll(selector)]
  }
  function concealed(node,exclude) {
    return exclude.has(node) || node.hidden || node.tagName==="SCRIPT" ||
      node.style.display==="none" || node.style.visibility==="hidden"
  }
  // Only copy bounded metadata. A selection never opens a file or allocates its size.
  function selection(el,step) {
    if(el.tagName!=="INPUT" || el.type!=="file")throw Error("expected file input")
    const {files}=step
    if(Object.keys(step).some(k=>!["op","selector","files"].includes(k)) ||
       !Array.isArray(files) || !files.length || files.length>8)throw Error("invalid file selection")
    if(files.length>1 && !el.multiple)throw Error("multiple files not allowed")
    return files.map(file=>{
      if(!file || typeof file!=="object" || Array.isArray(file) ||
         Object.keys(file).some(k=>!["name","type","size","lastModified"].includes(k)))
        throw Error("invalid file metadata")
      const {name,type="",size=0,lastModified=0}=file
      if(typeof name!=="string" || name==="." || name===".." ||
         !/^[^\\/:\x00-\x1f\x7f-\x9f]{1,128}$/u.test(name) ||
         typeof type!=="string" || type.length>100 || /[^\x20-\x7e]/.test(type) ||
         !Number.isSafeInteger(size) || size<0 || !Number.isSafeInteger(lastModified) || lastModified<0)
        throw Error("invalid file metadata")
      return {name,type,size,lastModified}
    })
  }
  function dispatch(step,hidden) {
    const matches=select(step.selector)
    if(matches.length!==1) throw Error("selector must match exactly once")
    const el=matches[0]
    const exclude=new Set(hidden?select(hidden):[])
    for(let p=el;p;p=p.parentElement)if(concealed(p,exclude)||p.disabled)throw Error("inactive target")
    const files=step.op==="files"?selection(el,step):null
    if(!files && el.tagName==="INPUT" && !["text","search","tel","url","email"].includes(el.type))
      throw Error("unsupported input")
    if(el.closest("a[href],form button[type=submit],form button:not([type])"))throw Error("unsupported default action")
    if(!ids.has(el)) throw Error("untracked element")
    const kind=files?"change":step.op==="input"?"input":"click"
    if(kind==="input"){
      if(!["INPUT","TEXTAREA"].includes(el.tagName) || typeof step.value!=="string") throw Error("invalid input")
      el.value=text(step.value)
    }
    const ctor=kind==="click"?dom.window.MouseEvent:dom.window.Event
    const path=[]
    const route=e=>{
      e.preventDefault()
      for(const node of e.composedPath())if(ids.has(node))path.push(ids.get(node))
    }
    doc.addEventListener(kind,route,{capture:true,once:true})
    el.dispatchEvent(new ctor(kind,{bubbles:true,cancelable:true}))
    if(path[0]!==ids.get(el))throw Error("event did not reach target")
    return files?{kind,path,files}:{kind,path,value:el.value??null}
  }
  function snapshot(hidden) {
    const exclude=new Set(hidden?select(hidden):[])
    const visible=[]
    function walk(n){
      if (n.nodeType===3) { if(n.nodeValue)visible.push(n.nodeValue); return }
      if(n.nodeType!==1 || concealed(n,exclude))return
      for (const child of n.childNodes) walk(child)
    }
    walk(nodes[3])
    return { visible, text:visible.join("") }
  }
  return {bridge,dispatch,snapshot,close:()=>dom.window.close()}
}

// Executed only inside the isolated guest, with its own DOM façade and event listeners.
function guest(bridge) {
  const all=[]
  const selections=new WeakMap()
  class FileList {
    constructor(files=[]){
      Object.defineProperty(this,"length",{value:files.length})
      for(const [index,file] of files.entries())this[index]=Object.freeze(file)
      Object.freeze(this)
    }
    item(index){return this[index>>>0]??null}
    [Symbol.iterator](){return Array.prototype.values.call(this)}
  }
  // Keep a live, element-only view for references retained across React commits.
  // Both the elements and the collection stay in the guest.
  const collections=new WeakMap()
  class HTMLCollection {
    constructor(){Object.defineProperty(this,"length",{value:0,writable:true})}
    item(index){return this[index>>>0]??null}
    namedItem(name){
      name=String(name)
      if(name)for(const el of this)if(el.getAttribute("id")===name||el.getAttribute("name")===name)return el
      return null
    }
    [Symbol.iterator](){return Array.prototype.values.call(this)}
  }
  function refreshChildren(parent){
    const list=collections.get(parent)?.list
    if(!list)return
    let i=0
    for(const node of parent.childNodes)if(node.nodeType===1)list[i++]=node
    for(let j=i;j<list.length;j++)delete list[j]
    list.length=i
  }
  class Node {
    constructor(id, type, name) {
      this.nodeType=type;this.nodeName=name;this._id=id;all[id]=this
      this.childNodes=[];this.parentNode=null;this.handlers=[]
    }
    get ownerDocument(){return document}
    get parentElement(){return this.parentNode}
    get firstChild(){return this.childNodes[0]||null}
    get lastChild(){return this.childNodes.at(-1)||null}
    get nextSibling(){const a=this.parentNode?.childNodes;return a?.[a.indexOf(this)+1]||null}
    contains(child){for(let n=child;n;n=n.parentNode)if(n===this)return true;return false}
    appendChild(child){return this.insertBefore(child,null)}
    insertBefore(child,next){
      if(child===next&&child.parentNode===this)return child
      if(child.parentNode)child.parentNode.removeChild(child)
      bridge("insert",[this._id,child._id,next?next._id:null])
      child.parentNode=this
      this.childNodes.splice(next?this.childNodes.indexOf(next):this.childNodes.length,0,child)
      refreshChildren(this)
      this._content=""
      return child
    }
    removeChild(child){
      bridge("remove",[this._id,child._id])
      this.childNodes.splice(this.childNodes.indexOf(child),1);child.parentNode=null
      refreshChildren(this)
      return child
    }
    get textContent(){return this.childNodes.length?this.childNodes.map(n=>n.textContent).join(""):this._content||""}
    set textContent(v){
      this._content=String(v??"")
      for(const c of this.childNodes)c.parentNode=null
      this.childNodes.length=0
      refreshChildren(this)
      bridge("content",[this._id,this._content])
    }
    get nodeValue(){return this.textContent}
    set nodeValue(v){this.textContent=v}
    addEventListener(type,fn,opt){this.handlers.push({type,fn,capture:opt===true||!!opt?.capture})}
    removeEventListener(type,fn){this.handlers=this.handlers.filter(x=>x.type!==type||x.fn!==fn)}
  }
  class Element extends Node {
    get children(){
      if(!collections.has(this)){
        const list=new HTMLCollection()
        const view=new Proxy(list,{
          set:()=>false,defineProperty:()=>false,deleteProperty:()=>false,preventExtensions:()=>false,
        })
        collections.set(this,{list,view})
        refreshChildren(this)
      }
      return collections.get(this).view
    }
    get childElementCount(){return this.children.length}
    get firstElementChild(){return this.children.item(0)}
    get lastElementChild(){return this.children.item(this.children.length-1)}
    constructor(tag,id){
      super(id??bridge("element",tag),1,tag.toUpperCase())
      this.tagName=this.nodeName;this.namespaceURI="http://www.w3.org/1999/xhtml"
      this.attrs=Object.create(null)
      // Product code clears what it set, often in an effect cleanup. A missing method
      // there fails every unmount, so keep the CSSStyleDeclaration basics together.
      const camel=name=>String(name).replace(/-([a-z])/g,(_,c)=>c.toUpperCase())
      const style=this.style={
        setProperty(name,val){style[name]=val==null?"":String(val)},
        getPropertyValue(name){
          const value=style[name]??style[camel(name)]
          return typeof value==="string"?value:""
        },
        removeProperty(name){
          const old=style.getPropertyValue(name)
          for(const key of new Set([String(name),camel(name)])){
            if(key==="display"||key==="visibility")style[key]=""
            else if(typeof style[key]!=="function")delete style[key]
          }
          return old
        },
      }
      for(const key of ["display","visibility"]) {
        let value=""
        Object.defineProperty(this.style,key,{get:()=>value,set:v=>{value=String(v);bridge("display",[this._id,key,value])}})
      }
    }
    get type(){return this.tagName==="INPUT"?(this.attrs.type??"text").toLowerCase():this.attrs.type??""}
    set type(v){this.setAttribute("type",v)}
    get multiple(){return this.hasAttribute("multiple")}
    set multiple(v){if(v)this.setAttribute("multiple","");else this.removeAttribute("multiple")}
    get files(){
      if(this.tagName!=="INPUT")return undefined
      if(this.type!=="file")return null
      if(!selections.has(this))selections.set(this,new FileList())
      return selections.get(this)
    }
    getAttribute(name){return this.attrs[name]??null}
    hasAttribute(name){return Object.hasOwn(this.attrs,name)}
    setAttribute(name,v){this.attrs[name]=String(v);bridge("set",[this._id,name,String(v)])}
    removeAttribute(name){delete this.attrs[name];bridge("unset",[this._id,name])}
    setAttributeNS(ns,k,v){this.setAttribute(k,v)}
    set innerHTML(v){
      if(this.tagName==="SCRIPT")return
      if(v==="<script></script>"){this.appendChild(new Element("script"));return}
      if(v===""){this.textContent="";return}
      throw Error("raw HTML unavailable")
    }
    focus(){document.activeElement=this}
  }
  for(const key of ["value","checked","disabled","selected"]) Object.defineProperty(Element.prototype,key,{
    configurable:true,
    get(){return this["_"+key]??(key==="value"?"":false)},
    set(v){
      const value=key==="value"?String(v):!!v
      if(key==="value" && value==="")selections.delete(this)
      this["_"+key]=value
      bridge("prop",[this._id,key,value])
    }
  })
  const document=new Node(0,9,"#document")
  const html=new Element("html",1), body=new Element("body",2), root=new Element("div",3)
  document.childNodes=[html];html.parentNode=document;html.childNodes=[body];body.parentNode=html
  body.childNodes=[root];root.parentNode=body
  Object.assign(document,{oninput:null,documentElement:html, body,activeElement:body,defaultView:globalThis,
    createElement:tag=>new Element(tag),createTextNode:v=>{const t=new Node(bridge("text",String(v)),3,"#text");t._content=String(v);return t},
    createElementNS:(ns,tag)=>{const el=new Element(tag);el.namespaceURI=ns;return el}})
  Object.assign(globalThis,{document,Node,Element,HTMLCollection,FileList,HTMLElement:Element,HTMLIFrameElement:class extends Element{}})
  return {root, dispatch({kind,path,value,files}){
    const target=all[path[0]]
    if(kind==="input")target._value=value
    if(kind==="change"){
      selections.set(target,new FileList(files))
      target._value="C:\\fakepath\\"+files[0].name
    }
    let stopped=false
    const event={type:kind,target,srcElement:target,bubbles:true,cancelable:true,button:0,
      preventDefault(){this.defaultPrevented=true},stopPropagation(){stopped=true}}
    for(const capture of [true,false]){
      for(const id of (capture?[...path].reverse():path)){
        const n=all[id];event.currentTarget=n
        for(const h of n.handlers) if(h.type===kind&&h.capture===capture)h.fn.call(n,event)
        if(stopped)return
      }
    }
  }}
}
module.exports={host,guest}
