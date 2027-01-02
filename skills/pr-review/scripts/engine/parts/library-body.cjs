"use strict"

// All input comes from one pinned package. Bind against these strings only:
// no host library, tsconfig, plugin, network or execution of dependency code.
const ts = require("typescript")
const path = require("node:path").posix

const MAX_TEXT = 2800, MAX_BLOCK = 580, MAX_METHODS = 36, MAX_DEPTH = 2, MAX_BLOCKS = 12
const executable = n => n && ts.isFunctionLike(n) && n.body
const nameOf = n => n?.name && (ts.isIdentifier(n.name) || ts.isStringLiteralLike(n.name) ||
  ts.isPrivateIdentifier(n.name)) ? n.name.text : ""
const unique = a => a.length === 1 ? a[0] : undefined
const hasStatic = n => !!n.modifiers?.some(m => m.kind === ts.SyntaxKind.StaticKeyword)
const line = (sf, pos) => sf.getLineAndCharacterOfPosition(pos).line + 1

function bind(pkg) {
  const files = new Map(), origins = new Map()
  for (const [id, js] of Object.entries(pkg.files)) {
    const mapped = Object.hasOwn(pkg.mapping || {}, id) ? pkg.mapping[id] : null
    const name = mapped?.source || id
    const sf = ts.createSourceFile("/pkg/" + id, mapped?.text ?? js, ts.ScriptTarget.Latest, true,
      ts.getScriptKindFromFileName(name))
    if (sf.parseDiagnostics.length) continue
    files.set(sf.fileName, sf)
    origins.set(sf, {path:name, sourceMap:!!mapped})
  }
  function localFile(from, name) {
    if (!/^\.{1,2}\//.test(name)) return
    const id = path.join(path.dirname(from), name)
    if (!id.startsWith("/pkg/")) return
    return [id, id+".js", id+"/index.js"].find(f => files.has(f))
  }
  const options = {noLib:true, allowJs:true, target:ts.ScriptTarget.Latest,
    module:ts.ModuleKind.CommonJS, moduleResolution:ts.ModuleResolutionKind.NodeJs, types:[]}
  const host = {
    getDefaultLibFileName:()=>"", useCaseSensitiveFileNames:()=>true,
    getCurrentDirectory:()=>"/", getCanonicalFileName:f=>f, getNewLine:()=>"\n",
    getSourceFile:f=>files.get(f), fileExists:f=>files.has(f), readFile:f=>files.get(f)?.text,
    resolveModuleNames(names, from) {
      return names.map(n => {
        const local = localFile(from,n)
        return local ? {resolvedFileName:local, extension:ts.extensionFromPath(local)} : undefined
      })
    }
  }
  const checker = ts.createProgram([...files.keys()], options, host).getTypeChecker()
  // A common Node entry delegates the entire export to a relative file.
  // Never choose among conditional (e.g. dev/production) branches.
  function unwrap(sf, seen = new Set()) {
    if (!sf || seen.has(sf)) return
    seen.add(sf)
    const symbol = checker.getSymbolAtLocation(sf) || sf.symbol
    const assignment = symbol?.exports?.get("export=")?.valueDeclaration
    const rhs = assignment?.right
    if (!rhs || !ts.isCallExpression(rhs) || !ts.isIdentifier(rhs.expression) ||
        rhs.expression.text !== "require" || !rhs.arguments.length || !ts.isStringLiteralLike(rhs.arguments[0])) return symbol
    const statements = sf.statements.filter(s => !ts.isPrologueDirective(s))
    if (statements.length !== 1 || statements[0].expression !== assignment) return
    return unwrap(files.get(localFile(sf.fileName,rhs.arguments[0].text)),seen)
  }
  const mod = unwrap(files.get("/pkg/" + pkg.entry))
  const named = new Map(mod ? checker.getExportsOfModule(mod).map(s => [s.name,s]) : [])
  const cjs = mod?.exports?.get("export=")
  function value(sym, depth = 0) {
    if (!sym || depth > 10) return
    if (sym.flags & ts.SymbolFlags.Alias) {
      const actual = checker.getAliasedSymbol(sym)
      if (actual?.declarations?.length) return value(actual, depth+1)
    }
    const declarations = sym.declarations || []
    const impl = declarations.filter(executable)
    if (impl.length > 1) return
    let node = impl[0] || sym.valueDeclaration || unique(declarations)
    if (!node) return
    if (ts.isVariableDeclaration(node) || ts.isPropertyAssignment(node) || ts.isPropertyDeclaration(node))
      node = node.initializer
    else if (ts.isExportAssignment(node)) node = node.expression
    else if (ts.isBinaryExpression(node)) node = node.right
    else if (ts.isPropertyAccessExpression(node) && ts.isBinaryExpression(node.parent))
      node = node.parent.right
    else if (ts.isShorthandPropertyAssignment(node))
      return value(checker.getShorthandAssignmentValueSymbol(node), depth+1)
    if (!node) return
    node = ts.skipOuterExpressions(node)
    if (ts.isIdentifier(node)) return value(checker.getSymbolAtLocation(node), depth+1)
    return node
  }
  function member(base, key, kind) {
    if (!base) return
    if (ts.isClassLike(base)) {
      if (kind === "new") return unique(base.members.filter(n => ts.isConstructorDeclaration(n) && n.body))
      const part = unique(base.members.filter(n => nameOf(n) === key && hasStatic(n) === (kind === "static")
        && (executable(n) || ts.isPropertyDeclaration(n))))
      return part && (part.initializer || part)
    }
    if (ts.isObjectLiteralExpression(base))
      return value(checker.getTypeAtLocation(base).getProperty(key))
  }
  function root(use) {
    let base = value(named.get(use.exported))
    if (!base && cjs) {
      const common = value(cjs)
      base = use.exported === "default" ? common : member(common,use.exported,"static")
    }
    if (use.kind === "new" && executable(base)) return base
    if (use.kind === "new" || use.member) return member(base,use.member,use.kind)
    return base
  }
  return {checker, origins, root}
}

function single(pkg, uses) {
  const {checker, origins, root} = bind(pkg)
  const queue = [], known = new Set(), pieces = [], gaps = new Set(), guardedFields = new Set()
  const short = "関連実装は抜粋です。省略した行や呼び出し先があります。"
  function add(fn, member, via = [], weight = 0) {
    if (!executable(fn) || known.has(fn)) return
    if (queue.length >= MAX_METHODS || via.length > MAX_DEPTH) return gaps.add(short)
    known.add(fn)
    queue.push({fn, member, via, weight:ts.isConstructorDeclaration(fn) ? weight-26 : weight})
  }
  for (const u of uses) {
    const fn = root(u)
    if (!executable(fn)) {
      gaps.add("公開先の処理を特定できません。" + [u.exported,u.member].filter(Boolean).join(".").slice(0,96))
      continue
    }
    add(fn, u.member || u.exported)
  }
  for (const entry of queue) {
    const {fn, member, via, weight} = entry
    const sf = fn.getSourceFile(), location = origins.get(sf)
    if (!location) continue
    const start = fn.getStart(), end = fn.getEnd()
    const lines = sf.getLineStarts()
    const lo = line(sf, start)
    // Keep original offsets, including when several methods share a minified line.
    const fragment = (a, b) => sf.text.slice(a,b).trimEnd()
    function pick(first, last, rank, field) {
      const left = Math.max(start,lines[line(sf,first)-1])
      const right = Math.min(end,lines[line(sf,last)] ?? end)
      const [a,b] = right-left <= MAX_BLOCK ? [left,right] : [first,last]
      const text = fragment(a,b)
      if (text && text.length <= MAX_BLOCK) pieces.push({entry, sf, a, b, rank:rank+weight, field, fragment})
      else gaps.add(short)
    }
    const tiny = end-start <= MAX_BLOCK
    if (tiny) pick(start, end, 87)
    else {
      gaps.add(short)
      pick(start, Math.min((lines[lo+1] ?? end)-1,fn.body.getStart()+1), via.length ? 47 : 102)
    }
    const guards = new Set()
    function fields(n) {
      if (ts.isPropertyAccessExpression(n) && n.expression.kind === ts.SyntaxKind.ThisKeyword) {
        const field = checker.getSymbolAtLocation(n.name)
        if (field) guardedFields.add(field)
      }
      ts.forEachChild(n,fields)
    }
    function walk(n) {
      if (n !== fn && (ts.isFunctionLike(n) || ts.isClassLike(n))) return
      if (ts.isCallExpression(n)) {
        const decl = checker.getResolvedSignature(n)?.declaration
        if (executable(decl) && origins.has(decl.getSourceFile())) {
          const guarded = ts.findAncestor(n, p => guards.has(p))
          const label = nameOf(decl) || nameOf(decl.parent) || nameOf(n.expression)
          add(decl,label || "()",[...via,member],guarded ? weight+15 : weight-25)
          if (!tiny) pick(n.getStart(),n.end,guarded ? 55 : 23)
        }
      }
      if (ts.isAwaitExpression(n)) {
        const stmt = ts.findAncestor(n, ts.isStatement)
        const next = stmt && stmt.parent.statements?.[stmt.parent.statements.indexOf(stmt)+1]
        if (next && ts.isIfStatement(next)) {
          const then = next.thenStatement
          const exit = ts.isBlock(then) ? then.statements.at(-1) : then
          const early = exit && (ts.isReturnStatement(exit) || ts.isThrowStatement(exit))
          if (early) {
            guards.add(next)
            fields(next.expression)
          }
          if (!tiny) pick(stmt.getStart(),Math.min(then.end,(lines[line(sf,n.end)+7] ?? end+1)-1),early ? 110 : 56)
        } else if (!tiny) pick(n.getStart(),n.end,30)
      }
      if (!tiny && ts.isBinaryExpression(n) && ts.isAssignmentOperator(n.operatorToken.kind) &&
          ts.isPropertyAccessExpression(n.left) && n.left.expression.kind === ts.SyntaxKind.ThisKeyword)
        pick(n.getStart(),n.end,39,checker.getSymbolAtLocation(n.left.name))
      if (!tiny && ts.isReturnStatement(n) && n.expression) pick(n.getStart(),n.end,42)
      ts.forEachChild(n,walk)
    }
    walk(fn.body)
  }
  // Read/write correspondence matters more than unrelated setup assignments.
  for (const p of pieces) if (guardedFields.has(p.field)) p.rank += 67
  let remaining = MAX_TEXT
  const selected = []
  for (const item of pieces.sort((a,b)=>b.rank-a.rank)) {
    const overlaps = selected.filter(p=>p.entry === item.entry && p.a <= item.b+100 && item.a <= p.b+100)
    if (!overlaps.length && selected.length >= MAX_BLOCKS) { gaps.add(short); continue }
    const a = Math.min(item.a,...overlaps.map(p=>p.a)), b = Math.max(item.b,...overlaps.map(p=>p.b))
    const text = item.fragment(a,b)
    const cost = text.length - overlaps.reduce((s,p)=>s+p.text.length,0)
    if (cost > remaining || text.length > MAX_BLOCK) { gaps.add(short); continue }
    remaining -= cost
    for (const overlap of overlaps) selected.splice(selected.indexOf(overlap),1)
    selected.push({...item,a,b,text})
  }
  selected.sort((a,b)=>queue.indexOf(a.entry)-queue.indexOf(b.entry) || a.a-b.a)
  const blocks = selected.map(({entry,sf,a,text})=>({...origins.get(sf),lo:line(sf,a),hi:line(sf,a+text.length-1),
    member:entry.member,text,via:entry.via.join(" → ")}))
  return {blocks, gaps:[...gaps]}
}

// Some public entries select one build at load time. Preserve both alternatives
// and their predicate. The review host's environment never selects a branch.
function alternatives(pkg) {
  const text = pkg.files[pkg.entry]
  if (!text || !text.includes("require") || Object.hasOwn(pkg.mapping || {}, pkg.entry)) return
  const sf = ts.createSourceFile("/pkg/" + pkg.entry, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS)
  if (sf.parseDiagnostics.length) return
  const cond = unique(sf.statements.filter(s => !ts.isPrologueDirective(s)))
  if (!cond || !ts.isIfStatement(cond) || !cond.elseStatement) return
  function target(stmt) {
    const item = ts.isBlock(stmt) ? unique(stmt.statements) : stmt
    if (!item || !ts.isExpressionStatement(item) || !ts.isBinaryExpression(item.expression)) return
    const {left, operatorToken, right} = item.expression
    if (left.getText(sf) !== "module.exports" || operatorToken.kind !== ts.SyntaxKind.EqualsToken ||
        !ts.isCallExpression(right) || right.expression.getText(sf) !== "require" ||
        right.arguments.length !== 1 || !ts.isStringLiteral(right.arguments[0])) return
    const name = right.arguments[0].text
    if (!/^\.{1,2}\//.test(name)) return
    const file = path.join(path.dirname(pkg.entry),name)
    return [file,file+".js",file+"/index.js"].find(f => Object.hasOwn(pkg.files,f))
  }
  const yes = target(cond.thenStatement), no = target(cond.elseStatement)
  const test = cond.expression.getText(sf).replace(/\s+/g," ")
  if (yes && no && test.length <= 160) return {yes, no, test}
}

function slice(pkg, uses) {
  const branches = alternatives(pkg)
  if (!branches) return single(pkg, uses)
  const {yes,no,test} = branches
  const left = single({...pkg,entry:yes}, uses)
  const right = single({...pkg,entry:no}, uses)
  const gaps = new Set(["公開先の実行条件は未確認です。両分岐の直接呼び出しを併記します。",
    ...left.gaps,...right.gaps])
  const blocks = []
  let remaining = MAX_TEXT
  for (const member of new Set(uses.map(u=>u.member || u.exported))) {
    const direct = result => result.blocks.filter(b=>!b.via && b.member === member)
    const a = direct(left), b = direct(right)
    const pair = [...a.map(x=>({...x, condition:test})),...b.map(x=>({...x, condition:"!("+test+")"}))]
    const size = pair.reduce((n,x)=>n+x.text.length,0)
    if (!a.length || !b.length || size > remaining || blocks.length + pair.length > MAX_BLOCKS) {
      gaps.add("両分岐の実装を揃えられないため未確認です。" + member.slice(0,96))
      continue
    }
    remaining -= size
    blocks.push(...pair)
  }
  return {blocks,gaps:[...gaps]}
}

module.exports = {slice}
if (require.main === module) {
  const {pkg, uses} = JSON.parse(require("node:fs").readFileSync(0,"utf8"))
  process.stdout.write(JSON.stringify(slice(pkg, uses)))
}
