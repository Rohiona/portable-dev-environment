"use strict"
const { ts } = require("../ast-try/lib.cjs")

const skip =
  /(^|\/)(__tests__|__mocks__|__fixtures__|tests?|test-support|fixtures?|testing|e2e|mocks?|stories)\/|\.(test|spec|fake|stories|d)\.[cm]?tsx?$/i
const label = (s) => typeof s === "string" && /^[\p{L}\p{N}_$.-]{1,64}$/u.test(s)
const ref = (file, line) => `repo/${file}:${line}`

// Deleted rows precede the next numbered row. Restore the old syntax in memory
// so a new declaration, a moved branch or a reformatted union is not an addition.
function changes(text) {
  const files = new Map()
  for (const block of text.split(/^===== /m).slice(1)) {
    const [file, ...rows] = block.split("\n")
    const added = new Set(),
      deleted = new Map()
    let pending = [],
      last
    function flush(line) {
      if (pending.length && line) deleted.set(line, pending)
      pending = []
    }
    for (const row of rows) {
      const m = /^ *(\d+) ([+ ]) /.exec(row)
      if (m) {
        last = Number(m[1])
        flush(last)
        if (m[2] === "+") added.add(last)
      } else if (row.startsWith("     - ")) pending.push(row.slice(7))
      else if (row === "…") {
        flush(last + 1)
        last = undefined
      }
    }
    flush(last + 1)
    files.set(file, { added, deleted })
  }
  return files
}

function before(sf, { added, deleted }) {
  const lines = sf.text.split("\n")
  const old = lines.flatMap((s, i) => (deleted.get(i + 1) || []).concat(added.has(i + 1) ? [] : [s]))
  const text = old.concat(deleted.get(lines.length + 1) || []).join("\n")
  const src = ts.createSourceFile(sf.fileName, text, ts.ScriptTarget.Latest)
  return new Map(src.statements.filter(ts.isTypeAliasDeclaration).map((d) => [d.name.text, d]))
}

function unwrap(t) {
  while (t && ts.isParenthesizedTypeNode(t)) t = t.type
  return t
}

// A discriminant is a required literal property with distinct values across
// every branch. Don't count literal changes to unrelated fields in a branch.
function branches(type) {
  const t = unwrap(type)
  const parts = ts.isUnionTypeNode(t) ? t.types.map(unwrap) : [t]
  if (!parts.every(ts.isTypeLiteralNode)) return []
  return parts.map((part) => {
    const fields = new Map()
    for (const p of part.members) {
      if (!ts.isPropertySignature(p) || p.questionToken || !label(p.name.text)) continue
      const field = unwrap(p.type)
      if (!field || !ts.isLiteralTypeNode(field)) continue
      const v = field.literal
      if ((ts.isStringLiteralLike(v) || ts.isNumericLiteral(v)) && label(v.text)) fields.set(p.name.text, v)
    }
    return fields
  })
}

function addition(oldType, type, added, line) {
  const old = branches(oldType),
    next = branches(type)
  if (!old.length || next.length <= old.length) return
  for (const key of next[0].keys()) {
    const identity = (v) => v && v.kind + ":" + v.text
    const values = (parts) => new Set(parts.map((p) => identity(p.get(key))))
    const prev = values(old),
      now = values(next)
    if (prev.size !== old.length || now.size !== next.length || now.has(undefined)) continue
    if (![...prev].every((v) => now.has(v))) continue
    const fresh = next.map((p) => p.get(key)).filter((v) => !prev.has(identity(v)) && added.has(line(v)))
    if (fresh.length) return { key, fresh }
  }
}

// Follow import/export aliases and plain type aliases by declaration identity.
// A type argument of Exclude/Extract or an intersection need not accept the new branch.
function resolve(type, checker, targets) {
  const seen = new Set()
  let t = unwrap(type)
  while (t) {
    if (ts.isUnionTypeNode(t)) {
      const rest = t.types.filter(
        (v) =>
          v.kind !== ts.SyntaxKind.UndefinedKeyword &&
          !(ts.isLiteralTypeNode(v) && v.literal.kind === ts.SyntaxKind.NullKeyword),
      )
      if (rest.length !== 1) return
      t = unwrap(rest[0])
    }
    if (!ts.isTypeReferenceNode(t)) return
    let symbol = checker.getSymbolAtLocation(t.typeName)
    if (symbol?.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol)
    if (symbol?.declarations?.length !== 1) return
    const d = symbol.declarations[0]
    if (targets.has(d)) return targets.get(d)
    if (!ts.isTypeAliasDeclaration(d) || seen.has(d)) return
    seen.add(d)
    t = unwrap(d.type)
  }
}

// Inspect only member declarations, never a type argument or a method parameter.
function members(type) {
  const t = unwrap(type)
  if (ts.isUnionTypeNode(t) || ts.isIntersectionTypeNode(t)) return t.types.flatMap(members)
  if (ts.isTypeLiteralNode(t) || ts.isInterfaceDeclaration(t) || ts.isClassDeclaration(t)) return t.members
  return []
}

function changed(edit, start, end) {
  if (!edit) return false
  for (let i = start; i <= end; i++)
    if (edit.added.has(i) || (i > start && edit.deleted.has(i))) return true
  return false
}

module.exports = function unionUse(L, diffText) {
  const edits = changes(diffText),
    targets = new Map()
  const sources = L.srcs.filter((sf) => !sf.isDeclarationFile && !skip.test(L.rel(sf.fileName)))
  for (const sf of sources) {
    const file = L.rel(sf.fileName),
      edit = edits.get(file)
    if (!edit?.added.size) continue
    let prior
    for (const d of sf.statements) {
      if (!ts.isTypeAliasDeclaration(d) || !ts.isUnionTypeNode(unwrap(d.type)) || !label(d.name.text))
        continue
      prior ??= before(sf, edit)
      const old = prior.get(d.name.text)
      const change = old && addition(old.type, d.type, edit.added, L.line)
      if (change) targets.set(d, { ...change, file, name: d.name.text, uses: new Map() })
    }
  }
  if (!targets.size) return []
  const checker = L.prog.getTypeChecker()
  for (const sf of sources) {
    const file = L.rel(sf.fileName),
      edit = edits.get(file)
    for (const owner of sf.statements) {
      if (!label(owner.name?.text)) continue
      for (const p of members(ts.isTypeAliasDeclaration(owner) ? owner.type : owner)) {
        if (!(ts.isPropertySignature(p) || ts.isPropertyDeclaration(p)) || !label(p.name.text)) continue
        const target = resolve(p.type, checker, targets)
        if (!target || file === target.file || target.uses.has(file)) continue
        const start = L.line(p),
          end = sf.getLineAndCharacterOfPosition(p.end).line + 1
        if (!changed(edit, start, end))
          target.uses.set(file, { name: owner.name.text + "." + p.name.text, ref: ref(file, start) })
      }
    }
  }
  const questions = []
  for (const { file, name, key, fresh, uses } of targets.values()) {
    if (uses.size < 2) continue
    const examples = [...uses.values()]
    const sites = [...new Set(fresh.map((v) => ref(file, L.line(v))))].map((ref) => ({ ref }))
    const values =
      fresh
        .slice(0, 3)
        .map((v) => `「${v.text}」`)
        .join("、") + (fresh.length > 3 ? "など" : "")
    const where = examples.map((p) => `${p.name}（${p.ref}）`).join("、")
    questions.push({
      kind: "共有型",
      sites,
      peers: examples.map((p) => p.ref),
      title: `共有型 ${name} に ${key} が${values}の選択肢を追加`,
      fact: `追加箇所は ${sites.map((s) => s.ref).join("、")}。${uses.size} ファイルで、今回変更のないプロパティが ${name} を参照している。例は ${where}。`,
      ask: "各利用先で追加された種類を扱えるか。編集画面で選んで保存した値を利用者向け画面で表示できるか。対象外の利用先では型や入力を制限しているか。",
    })
  }
  return questions
}
