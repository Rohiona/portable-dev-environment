// node parts/firestore.cjs <repo> <diff.txt>  —  変更後の構文から、確認箇所だけをまとめる。
"use strict"
const fs = require("node:fs")
const path = require("node:path")
const ts = require("typescript")

function changes(diff) {
  const files = new Map()
  let lines, additions, prev, replacing
  for (const row of diff.split("\n")) {
    if (row.startsWith("===== ")) {
      const name = row.slice(6)
      lines = undefined
      if (!/\.(?:tsx?|[cm]ts)$/.test(name) || /\.d\.[cm]?ts$/.test(name)) continue
      if (/[\\:\x00-\x1f]/.test(name) || name.split("/").some((p) => !p || p === "." || p === ".."))
        continue
      if (
        /(^|[\/._-])(__)?(tests?|testing|specs?|e2e|mocks?|fakes?|stories|fixtures?|docs)(__)?([\/._-]|$)/i.test(
          name,
        )
      )
        continue
      if (/(^|\/)(?:[Tt]est|[Mm]ock|[Ff]ake)[A-Z]/.test(name)) continue
      lines = new Set()
      additions = new Set()
      files.set(name, { lines, additions })
      prev = undefined
      replacing = false
    } else if (lines) {
      const match = /^ *(\d+) ([+ ]) /.exec(row)
      if (match) {
        prev = Number(match[1])
        if (match[2] === "+") {
          lines.add(prev)
          if (!replacing) additions.add(prev)
        } else replacing = false
      } else if (row === "…") {
        prev = undefined
        replacing = false
      } else if (row.startsWith("     - ")) {
        if (prev !== undefined) lines.add(prev + 0.5)
        replacing = true
      }
    }
  }
  return files
}

// The compiler sees one in-memory file. No project configuration, libraries or imports are loaded.
function symbols(source) {
  const program = ts.createProgram(
    [source.fileName],
    { noResolve: true, noLib: true, types: [] },
    {
      getSourceFile: (f) => (f === source.fileName ? source : undefined),
      fileExists: (f) => f === source.fileName,
      readFile: () => undefined,
      getCurrentDirectory: () => "",
      getCanonicalFileName: (f) => f,
      useCaseSensitiveFileNames: () => true,
      getDefaultLibFileName: () => "",
      getNewLine: () => "\n",
    },
  )
  const checker = program.getTypeChecker()
  return {
    decl: (n) => checker.getSymbolAtLocation(n)?.declarations?.[0],
    resultType: (call) => checker.getResolvedSignature(call)?.declaration?.type,
  }
}

function setMode(options) {
  const unknown = "マージの有無は未判定"
  if (!options) return "全体を置換"
  options = ts.skipOuterExpressions(options)
  if (!ts.isObjectLiteralExpression(options)) return unknown
  const fields = options.properties
  if (fields.length === 0) return "全体を置換"
  const field = fields[0]
  if (fields.length !== 1 || !(ts.isPropertyAssignment(field) || ts.isShorthandPropertyAssignment(field)))
    return unknown
  if (field.name.text === "mergeFields") return "mergeFields 指定"
  if (field.name.text !== "merge" || !field.initializer) return unknown
  const kind = ts.skipOuterExpressions(field.initializer).kind
  return kind === ts.SyntaxKind.TrueKeyword
    ? "マージ"
    : kind === ts.SyntaxKind.FalseKeyword
      ? "全体を置換"
      : unknown
}

// Only short schema names can leave this scanner. Never emit a document ID or a field value.
function schemaName(name, collection = false) {
  if (!/^[A-Za-z_][A-Za-z0-9_-]{0,47}$/.test(name) || (!collection && name.includes("-"))) return ""
  if (/^(?:gh[pousr]_|github_pat_|[sr]k[-_]|xox[a-z]-|AKIA|ASIA|AIza|eyJ)|[a-f0-9]{20,}/i.test(name))
    return ""
  return name
}

function memberCall(expr, method) {
  expr = ts.skipOuterExpressions(expr)
  if (
    ts.isCallExpression(expr) &&
    ts.isPropertyAccessExpression(expr.expression) &&
    expr.expression.name.text === method
  )
    return expr
}

function inspect(file, code, lines, additions, groups) {
  const src = ts.createSourceFile(file, code, ts.ScriptTarget.Latest, true)
  const { decl, resultType } = symbols(src)
  const line = (pos) => src.getLineAndCharacterOfPosition(pos).line + 1
  const ref = (n) => {
    const token =
      ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) ? n.expression.name : n
    return `repo/${file}:${line(token.getStart(src))}`
  }
  const touched = (n) => {
    const from = line(n.getStart(src)),
      to = line(n.end)
    return lines.some((i) => from <= i && i <= to)
  }
  const imported = new Map(),
    calls = [],
    batches = new Map(),
    callbacks = new Map(),
    transactions = new Map()
  function walk(node) {
    if (
      ts.isImportDeclaration(node) &&
      /^(?:firebase\/firestore(?:\/lite)?|firebase-admin\/firestore|@google-cloud\/firestore)$/.test(
        node.moduleSpecifier.text,
      )
    ) {
      const bindings = node.importClause?.namedBindings
      if (bindings && ts.isNamespaceImport(bindings)) imported.set(bindings, "*")
      else
        for (const spec of bindings?.elements || [])
          imported.set(spec, (spec.propertyName || spec.name).text)
    }
    ts.forEachChild(node, walk)
    if (ts.isCallExpression(node)) calls.push(node)
  }
  walk(src)
  const hasFirestoreType = [...imported.values()].some((name) => name === "Firestore" || name === "*")
  function sdk(expr) {
    if (ts.isIdentifier(expr)) return imported.get(decl(expr))
    if (ts.isPropertyAccessExpression(expr) && imported.get(decl(expr.expression)) === "*")
      return expr.name.text
    if (ts.isQualifiedName(expr) && imported.get(decl(expr.left)) === "*") return expr.right.text
  }

  // Only follow short, local chains. In particular a method named "set" alone is not evidence.
  function owner(expr, depth = 0, strict = false) {
    if (!expr || depth > 8) return
    expr = ts.skipOuterExpressions(expr)
    if (batches.has(expr)) return batches.get(expr)
    if (ts.isCallExpression(expr)) {
      const name = sdk(expr.expression)
      if (name === "getFirestore" || (!strict && expr.expression.name?.text === "firestore")) return "db"
      if (name === "doc" || name === "collection") return name
      const type = hasFirestoreType && resultType(expr)
      if (type && ts.isTypeReferenceNode(type) && sdk(type.typeName) === "Firestore") return "db"
      if (!ts.isPropertyAccessExpression(expr.expression)) return
      const method = expr.expression.name.text
      const base = owner(expr.expression.expression, depth + 1, strict)
      if (method === "doc" && (base === "db" || base === "collection")) return "doc"
      if (method === "collection" && (base === "db" || base === "doc")) return "collection"
      if (method === "withConverter" || (base?.ops && writes.has(method))) return base
    }
    if (ts.isNewExpression(expr) && sdk(expr.expression) === "Firestore") return "db"
    if (!ts.isIdentifier(expr) && !ts.isPropertyAccessExpression(expr)) return
    const d = decl(expr)
    if (transactions.has(d)) return transactions.get(d)
    if (d?.type && !ts.isFunctionLike(d) && ts.isTypeReferenceNode(d.type)) {
      const name = sdk(d.type.typeName)
      if (name === "Firestore") return "db"
      if (name === "DocumentReference") return "doc"
      if (name === "CollectionReference") return "collection"
    }
    if (d?.initializer && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const) {
      const value = owner(d.initializer, depth + 1, strict)
      if (value || ts.isNewExpression(d.initializer)) return value
    }
    if (!strict && /^(db|database|firestore)$/.test(ts.isIdentifier(expr) ? expr.text : expr.name.text))
      return "db"
  }

  function localValue(expr) {
    expr = ts.skipOuterExpressions(expr)
    const d = ts.isIdentifier(expr) && decl(expr)
    if (d?.initializer && ts.isVariableDeclaration(d) && d.parent.flags & ts.NodeFlags.Const) {
      return ts.skipOuterExpressions(d.initializer)
    }
    return expr
  }

  function fieldsOf(data) {
    const value = localValue(data)
    let members
    if (ts.isObjectLiteralExpression(value)) members = value.properties
    else if (ts.isIdentifier(value)) {
      let type = decl(value)?.type
      if (type && ts.isTypeReferenceNode(type)) {
        const d = decl(type.typeName)
        if (d && ts.isTypeAliasDeclaration(d)) type = d.type
        if (d && ts.isInterfaceDeclaration(d) && !d.heritageClauses) members = d.members
      }
      if (type && ts.isTypeLiteralNode(type)) members = type.members
    }
    if (!members || members.length > 64) return []
    const fields = new Set()
    for (const p of members) {
      if (!(ts.isPropertySignature(p) || ts.isPropertyAssignment(p) || ts.isShorthandPropertyAssignment(p)))
        return []
      if (!(ts.isIdentifier(p.name) || ts.isStringLiteral(p.name)) || !schemaName(p.name.text)) return []
      fields.add(p.name.text)
    }
    return [...fields]
  }

  // An edit to an existing write is still relevant to setMode, but does not introduce a collection.
  const existing = new Set(),
    stores = new Map()
  function storeSite(call) {
    if (src.parseDiagnostics.length || !call.arguments.length || call.arguments.some(ts.isSpreadElement))
      return
    if (call.arguments.length > (call.expression.name.text === "set" ? 2 : 1)) return
    const doc = memberCall(call.expression.expression, "doc")
    const collection = doc && memberCall(doc.expression.expression, "collection")
    if (
      !collection ||
      collection.arguments.length !== 1 ||
      doc.arguments.length > 1 ||
      doc.arguments.some(ts.isSpreadElement)
    )
      return
    if (owner(collection.expression.expression, 0, true) !== "db") return
    const arg = localValue(collection.arguments[0])
    const name = ts.isStringLiteralLike(arg) && schemaName(arg.text, true)
    if (!name) return
    if (![collection, doc, call].every((c) => additions.has(line(c.expression.name.getStart(src))))) {
      existing.add(name)
      return
    }
    const id = doc.arguments[0] && ts.skipOuterExpressions(doc.arguments[0])
    let idField = ""
    if (id && ts.isIdentifier(id)) idField = schemaName(id.text)
    else if (id && ts.isPropertyAccessExpression(id) && ts.isIdentifier(id.expression))
      idField = schemaName(id.name.text)
    const location = ref(call),
      key = location + "/" + name
    const fields = fieldsOf(call.arguments[0]),
      previous = stores.get(key)
    if (!previous) stores.set(key, { ref: location, collection: name, fields, idField })
    else {
      // Two writes on the same line may have different shapes. Keep only unambiguous details.
      if (previous.idField !== idField) previous.idField = ""
      if (previous.fields.join() !== fields.join()) previous.fields = []
    }
  }

  const writes = new Set(["create", "set", "update", "delete"])
  const site = (n, operation) => ({ ref: ref(n), operation })
  for (const call of calls) {
    const e = call.expression,
      fn = sdk(e)
    const method = ts.isPropertyAccessExpression(e) ? e.name.text : ""
    if (fn === "writeBatch" || (method === "batch" && owner(e.expression) === "db")) {
      batches.set(call, { call, ops: [] })
    } else if (fn === "runTransaction" || (method === "runTransaction" && owner(e.expression) === "db")) {
      let cb = call.arguments[fn === "runTransaction" ? 1 : 0]
      if (cb && ts.isIdentifier(cb)) {
        const d = decl(cb)
        cb = d?.initializer || d
      }
      if (!cb || !ts.isFunctionLike(cb) || !cb.body || !(touched(call) || touched(cb))) continue
      const group = callbacks.get(cb) || { starts: [], cb, ops: [] }
      group.starts.push(site(call, "runTransaction"))
      callbacks.set(cb, group)
      if (cb.parameters[0]) transactions.set(cb.parameters[0], group)
    }
  }

  for (const call of calls) {
    const e = call.expression,
      member = ts.isPropertyAccessExpression(e)
    const method = member ? e.name.text : e.text
    const base = member && owner(e.expression)
    if (base === "doc" && (method === "set" || method === "create")) storeSite(call)
    if (
      base?.ops &&
      (writes.has(method) || (base.cb ? /^get(All|Aggregate)?$/.test(method) : method === "commit"))
    ) {
      base.ops.push({ call, method })
    } else if (
      callbacks.size &&
      /^(fetch|send|publish|notify|enqueue|emit|dispatch|post)(?:[A-Z_]|$)/.test(method)
    ) {
      const group = callbacks.get(ts.findAncestor(call.parent, ts.isFunctionLike))
      if (group) group.ops.push({ call, method: method.replace(/[A-Z_].*/, "…") })
    }
    const fn = sdk(e)
    const index =
      fn === "setDoc" ? 2 : method === "set" && base === "doc" ? 1 : method === "set" && base?.ops ? 2 : 0
    if (
      index &&
      call.arguments.length >= index &&
      touched(call) &&
      !call.arguments.some(ts.isSpreadElement)
    ) {
      groups.set.push([
        site(call, `${fn === "setDoc" ? "setDoc" : "set"}（${setMode(call.arguments[index])}）`),
      ])
    }
  }
  for (const store of stores.values()) if (!existing.has(store.collection)) groups.stores.push(store)
  for (const { starts, cb, ops } of callbacks.values()) {
    if (!starts.some((s) => s.ref === ref(cb))) starts.push(site(cb, "コールバック"))
    groups.tx.push(starts.concat(ops.map((o) => site(o.call, o.method))))
  }
  for (const { call, ops } of batches.values()) {
    // A deletion just after the last write could have removed the commit.
    const gap =
      !ops.some((o) => o.method === "commit") && lines.includes(line((ops.at(-1)?.call || call).end) + 0.5)
    if (gap || touched(call) || ops.some((o) => touched(o.call))) {
      groups.batch.push([site(call, "バッチ作成"), ...ops.map((o) => site(o.call, o.method))])
    }
  }
}

function extract(root, diff, io = fs) {
  const groups = { tx: [], batch: [], set: [], stores: [] },
    questions = []
  const stat = (f) => io.lstatSync(f, { throwIfNoEntry: false })
  files: for (const [file, { lines, additions }] of changes(diff)) {
    if (!lines.size) continue
    let current = root
    for (const part of file.split("/")) {
      if (!stat(current)?.isDirectory()) continue files
      current = path.join(current, part)
    }
    if (stat(current)?.isFile()) {
      inspect(file, io.readFileSync(current, "utf8"), [...lines], additions, groups)
    }
  }
  function add(rows, title, ask) {
    if (!rows.length) return
    const fact = rows.map((row) => row.map((s) => `${s.operation} ${s.ref}`).join("、")).join("\n")
    questions.push({ kind: "Firestore", title, fact, ask, sites: rows.flat() })
  }
  add(
    groups.tx,
    "Firestore のトランザクションと再試行",
    "各分岐で読み取りを終えてから書き込んでいますか。コールバックの再試行時に外部への送信などが重なる箇所はありますか。",
  )
  add(
    groups.batch,
    "Firestore の一括書き込み",
    "各分岐でどの書き込みをまとめ、どこで commit の完了や失敗を確認しますか。",
  )
  add(
    groups.set,
    "Firestore の set と既存フィールド",
    "既存のドキュメントに書き込むとき、指定していないフィールドを残すかどうかは意図どおりですか。",
  )
  return { questions, notes: [], stores: groups.stores }
}

module.exports = extract
if (require.main === module) {
  const [root, diff] = process.argv.slice(2)
  process.stdout.write(JSON.stringify(extract(root, fs.readFileSync(diff, "utf8"))))
}
