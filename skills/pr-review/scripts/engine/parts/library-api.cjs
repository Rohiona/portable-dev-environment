"use strict"

// Bind the import to a specific signature, then follow only its result.
// Inputs are text from a snapshot, never JavaScript modules to load.
const ts = require("typescript")
const path = require("node:path")
const fs = require("node:fs")
const { isBuiltin } = require("node:module")
const { related } = require("./option-notes.cjs")

function walk(node, visit) {
  visit(node)
  ts.forEachChild(node, child => walk(child, visit))
}

const line = node => node.getSourceFile().getLineAndCharacterOfPosition(node.getStart()).line + 1
const external = name => !name.startsWith(".") && !name.startsWith("/") && !/^(?:@\/|~\/|#)/.test(name) && !isBuiltin(name)
const parse = (name, body) => ts.createSourceFile(name, body, ts.ScriptTarget.Latest, true)

function discover(sources) {
  const uses = [], gaps = []
  for (const [index, s] of sources.entries()) {
    const file = parse(s.file, s.text)
    if (file.parseDiagnostics.length) {
      gaps.push(s.side + "/" + s.file + "　構文を確認できません。")
      continue
    }
    const seen = new Set()
    walk(file, n => {
      let spec, dynamic = false
      if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n)) {
        if (n.isTypeOnly || n.importClause?.isTypeOnly) return
        spec = n.moduleSpecifier
      } else if (ts.isCallExpression(n) && (n.expression.kind === ts.SyntaxKind.ImportKeyword ||
                 (ts.isIdentifier(n.expression) && n.expression.text === "require"))) {
        spec = n.arguments[0]
        dynamic = true
        if (!spec || !ts.isStringLiteralLike(spec)) {
          gaps.push(s.side + "/" + s.file + ":" + line(n) + "　読み込み先が動的です。")
          return
        }
      }
      if (!spec || !ts.isStringLiteralLike(spec) || !external(spec.text)) return
      const key = dynamic + ":" + spec.text
      if (seen.has(key)) return
      seen.add(key)
      uses.push({index, spec:spec.text, at:line(n), dynamic})
    })
  }
  return {uses, gaps}
}

function program(sources, uses, packages) {
  // No host file lookups for unresolved imports, tsconfigs, plugins or ambient types.
  const files = new Map(), links = new Map(), roots = [], owners = new Map()
  for (const [i, source] of sources.entries()) {
    const name = "/app/" + i + path.extname(source.file)
    roots.push(name)
    files.set(name, source.text)
    links.set(name, new Map())
  }
  for (const [i, pkg] of packages.entries()) {
    for (const [name, text] of Object.entries(pkg.files)) {
      const id = "/deps/" + i + "/" + name
      files.set(id, text)
      owners.set(id, {pkg:i, name})
    }
  }
  for (const {index, spec, pkg} of uses) {
    links.get(roots[index]).set(spec, "/deps/" + pkg + "/" + packages[pkg].entry)
  }
  const builtin = path.join(path.dirname(require.resolve("typescript")), "lib.es5.d.ts")
  files.set("/lib.d.ts", fs.readFileSync(builtin, "utf8"))
  const options = { noEmit:true, types:[], skipLibCheck:true, strictNullChecks:true,
    allowJs:true, jsx:ts.JsxEmit.Preserve, target:ts.ScriptTarget.ESNext,
    module:ts.ModuleKind.ESNext, moduleResolution:ts.ModuleResolutionKind.Bundler }
  const host = {
    getDefaultLibFileName:()=>"/lib.d.ts", getCurrentDirectory:()=>"/",
    getCanonicalFileName:f=>f, useCaseSensitiveFileNames:()=>true,
    fileExists:f=>files.has(f), readFile:f=>files.get(f), getNewLine:()=>"\n",
    getSourceFile:f=>files.has(f)?parse(f, files.get(f)):undefined,
    resolveModuleNames(names, from) {
      return names.map(name => {
        const direct = links.get(from)?.get(name)
        if (direct && files.has(direct))
          return {resolvedFileName:direct, extension:ts.extensionFromPath(direct), isExternalLibraryImport:true}
        if (!name.startsWith(".") || !owners.has(from)) return
        const match = ts.resolveModuleName(name, from, options, host).resolvedModule
        if (match && owners.get(match.resolvedFileName)?.pkg === owners.get(from).pkg) return match
      })
    }
  }
  const p = ts.createProgram([...roots,"/lib.d.ts"], options, host)
  const invalid = new Set()
  for (const f of p.getSourceFiles()) {
    if (owners.has(f.fileName) && f.parseDiagnostics.length) invalid.add(owners.get(f.fileName).pkg)
  }
  return {files: roots.map(r => p.getSourceFile(r)), checker: p.getTypeChecker(), owners, invalid}
}

// Recognise literal properties, shorthand, aliases, and const object spreads.
// An unknown spread, mutation or computed key can invalidate an omission.
function optionState(arg, key, checker, refs, depth=0) {
  if (!arg) return "omitted"
  if (depth > 6) return "unknown"
  if (ts.isParenthesizedExpression(arg) || ts.isAsExpression(arg) || ts.isSatisfiesExpression(arg))
    return optionState(arg.expression,key,checker,refs,depth+1)
  if (ts.isIdentifier(arg)) {
    const sym = checker.getSymbolAtLocation(arg)
    const decl = sym?.valueDeclaration
    if (!decl || !ts.isVariableDeclaration(decl) || !(decl.parent.flags & ts.NodeFlags.Const) ||
        !decl.initializer || (refs.get(sym)||[]).some(id => {
          const p = id.parent
          return !(ts.isSpreadAssignment(p) || id === arg)
        })) return "unknown"
    return optionState(decl.initializer,key,checker,refs,depth+1)
  }
  if (!ts.isObjectLiteralExpression(arg)) return "unknown"
  let result = "omitted"
  for (const prop of arg.properties) {
    if (ts.isSpreadAssignment(prop)) {
      const value = optionState(prop.expression,key,checker,refs,depth+1)
      if (value !== "omitted") result = value
    } else if (!prop.name || ts.isComputedPropertyName(prop.name)) {
      result = "unknown"
    } else if (prop.name.text === key) result = "specified"
  }
  return result
}

const property = n => ts.isPropertyAccessExpression(n) ? n.name.text :
  ts.isElementAccessExpression(n) && ts.isStringLiteralLike(n.argumentExpression) ? n.argumentExpression.text : null
function outputs(call, checker, refs) {
  const uses=[], queue=[[call,checker.getTypeAtLocation(call)]], visited=new Set()
  function bind(name,t) {
    if (ts.isIdentifier(name)) {
      for (const id of refs.get(checker.getSymbolAtLocation(name))||[]) queue.push([id,t])
    } else if (ts.isArrayBindingPattern(name)) {
      const elem=t.getNumberIndexType()
      if(elem)for(const item of name.elements)if(item.name&&!item.dotDotDotToken)bind(item.name,elem)
    } else if(ts.isObjectBindingPattern(name)) {
      for(const item of name.elements) {
        const key=(item.propertyName||item.name).text
        if(key&&!item.dotDotDotToken)uses.push([item,t,key])
      }
    }
  }
  while(queue.length) {
    const [node,t]=queue.pop()
    if(visited.has(node)||!t)continue
    visited.add(node)
    const up=node.parent
    if(ts.isAwaitExpression(up))queue.push([up,checker.getAwaitedType(t)])
    else if(ts.isParenthesizedExpression(up)||ts.isNonNullExpression(up)||ts.isAsExpression(up))queue.push([up,t])
    else if(ts.isVariableDeclaration(up)&&up.initializer===node&&(up.parent.flags & ts.NodeFlags.Const))bind(up.name,t)
    else if(ts.isElementAccessExpression(up)&&up.expression===node&&ts.isNumericLiteral(up.argumentExpression))
      queue.push([up,t.getNumberIndexType()])
    else if(property(up)&&up.expression===node)uses.push([up,t,property(up)])
  }
  return uses
}

function fileInfo(sf, checker) {
  const refs=new Map(),calls=[], types=new Map(), terms=new Set()
  walk(sf,n=>{
    if(ts.isCallExpression(n))calls.push(n)
    if(ts.isIdentifier(n)&&!ts.isDeclarationName(n)){
      const sym=checker.getSymbolAtLocation(n)
      if(sym){ if(!refs.has(sym))refs.set(sym,[]);refs.get(sym).push(n) }
    }
    if(ts.isPropertyAccessExpression(n)){
      const sym=checker.getSymbolAtLocation(n.name)
      const decl=sym?.valueDeclaration
      if(decl&&ts.isEnumMember(decl)) {
        if(!types.has(decl.parent))types.set(decl.parent,new Set())
        types.get(decl.parent).add(n.name.text)
        terms.add(n.name.text)
      }
    }
    if(ts.isPropertyAssignment(n)&&ts.isStringLiteralLike(n.initializer))
      terms.add(n.initializer.text)
  })
  return {refs,calls,types,terms}
}

const docs = n => (n.jsDoc||[]).map(c=>c.getText()).join(" ")
const clean = s => s.replace(/[\s\u0000-\u001f]+/gu," ").trim()
function declaredDefault(node){
  const tag=ts.getJSDocTags(node).find(t=>["default","defaultValue"].includes(t.tagName.text))
  if(!tag)return
  const val=clean(tag.getText().replace(/^@\w+\s*/u,"").split(/\n/)[0].replace(/`/g,""))
  if(val && val.length<=120)return val
}
function linksTo(node,owner,field){
  if(!owner)return false
  const matches=docs(node).matchAll(/(?:\{@link(?:code|plain)?\s+|@see\s+)([\w$.]+)[.#]([\w$]+)/gu)
  return [...matches].some(m=>m[1].split(".").pop()===owner && m[2]===field)
}
// A shared word alone cannot connect an option to a result field.
// Require a documentation link between declarations on this resolved signature.
function linksFor(call, context) {
  const { checker, own, refs, ref } = context
  const sig = checker.getResolvedSignature(call)
  const decl = sig?.getDeclaration()
  if (!decl || !own(decl)) return []
  const uses = outputs(call, checker, refs)
  if (!uses.length) return []
  const params = sig.parameters.map((param, i) => {
    const opts = checker.getNonNullableType(checker.getTypeOfSymbolAtLocation(param, call))
    const names = new Set([opts.aliasSymbol?.name, opts.symbol?.name, decl.parameters[i]?.type?.getText()])
    return { names, arg: call.arguments[i], props: opts.getProperties() }
  })
  const result = []
  for (const [read, type, key] of uses) {
    const actual = checker.getNonNullableType(type)
    const fields = checker.getPropertyOfType(actual, key)?.declarations || []
    for (const field of fields.filter(own)) {
      const owners = [actual.aliasSymbol?.name, actual.symbol?.name, field.parent.name?.text]
      for (const { names, arg, props } of params) {
        for (const prop of props) {
          const fromField = [...names].some(n => linksTo(field, n, prop.name))
          for (const opt of (prop.declarations || []).filter(own)) {
            if (!fromField && !owners.some(n => linksTo(opt, n, key))) continue
            const status = call.arguments.some(ts.isSpreadElement) ? "unknown" :
              optionState(arg, prop.name, checker, refs)
            result.push({
              api: decl.name?.getText() || call.expression.getText(), call: line(call),
              signature: ref(decl), read: line(read), output: key, field: ref(field),
              option: prop.name, definition: ref(opt), status, default: declaredDefault(opt) || null,
            })
          }
        }
      }
    }
  }
  return result
}

const distinct = rows => [...new Map(rows.map(x => [JSON.stringify(x), x])).values()]

function inspect({ sources, uses, packages }) {
  const { files, checker, owners, invalid } = program(sources, uses, packages)
  const location = n => owners.get(n.getSourceFile().fileName)
  const details = files.map(sf => fileInfo(sf, checker))
  const byScope = new Map()
  const norm = s => s.toLowerCase().replace(/[- _]/g, "")
  for (const [i, d] of details.entries()) {
    const { scope, side } = sources[i]
    if (!byScope.has(scope)) byScope.set(scope, { before: new Set(), repo: new Set() })
    for (const term of d.terms) byScope.get(scope)[side].add(norm(term))
  }
  return uses.map(({ index, spec, pkg, at, dynamic }) => {
    const { refs, calls, types, terms } = details[index]
    const own = n => location(n)?.pkg === pkg
    const ref = n => location(n).name + ":" + line(n)
    const links = [], notes = [], gaps = []
    const imp = files[index].statements.find(s => ts.isImportDeclaration(s) && s.moduleSpecifier.text === spec)
    if (invalid.has(pkg)) gaps.push("型宣言に構文上のエラーがあります。")
    if (dynamic || !imp) gaps.push("動的な読み込み・再公開の先は未追跡です。")
    if (!gaps.length) {
      for (const call of calls) links.push(...linksFor(call, { checker, own, refs, ref }))
      const { scope, side } = sources[index]
      const other = byScope.get(scope)[side === "repo" ? "before" : "repo"]
      const common = [...terms].filter(k => other.has(norm(k)))
      for (const [decl, used] of types) {
        if (!own(decl)) continue
        for (const note of related({ ts, declaration: decl, used: [...used], terms: common })) {
          notes.push({ ...note, enum: decl.name.text, ref: location(decl).name + ":" + note.line })
        }
      }
    }
    return { index, spec, at, links: distinct(links), notes: distinct(notes), gaps }
  })
}

module.exports = { discover, inspect }
if (require.main === module) {
  const data = JSON.parse(fs.readFileSync(0, "utf8"))
  process.stdout.write(JSON.stringify(data.action === "scan" ? discover(data.sources) : inspect(data)))
}
