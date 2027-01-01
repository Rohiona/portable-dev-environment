"use strict"

// Dictionary keys, language codes and file contents all come from the saved
// snapshots. No locale tools, plugins, or application modules are executed.
const fs = require("node:fs")
const path = require("node:path")
const ts = require("typescript")
const { indexSnapshot } = require("../ast-try/projects.cjs")

function catalogs(diff) {
  const groups = new Map()
  for (const [, file] of diff.matchAll(/^===== (.+\.json)$/gm)) {
    if (/(^|\/)(__tests__|tests?|fixtures?|mocks?|stories)\//.test(file)) continue
    // e.g. texts/de/menu.json or texts/de.json. Only compare corresponding files.
    const match = /^(.*\/)?([a-z]{2}(?:[-_][a-zA-Z]{2,4}){0,2})(\/[^/]+\.json|\.json)$/.exec(file)
    if (!match) continue
    const [, root, language, suffix] = match
    const group = (root || "") + "*" + suffix
    if (!groups.has(group)) groups.set(group, new Map())
    groups.get(group).set(language, file)
  }
  return [...groups.values()].filter(group => group.size > 1)
}

// Only exact paths from the snapshot index may be opened. In particular a
// filename taken from a diff header cannot traverse symlinks or parent paths.
function reader(folder, snapshot) {
  const root = path.resolve(folder)
  const files = new Set([...(snapshot || indexSnapshot(root)).configs].map(full => path.relative(root, full)))
  return file => {
    if (!files.has(file)) return new Map()
    const full = path.join(root, file)
    if (fs.lstatSync(full).size > 2 * 1024 * 1024) throw new Error("catalog size")
    const sf = ts.parseJsonText(file, fs.readFileSync(full, "utf8"))
    if (sf.parseDiagnostics.length || !sf.statements.length) throw new Error("invalid JSON")
    const entries = new Map()
    function visit(node, keys) {
      if (ts.isStringLiteral(node) && keys.length) {
        const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1
        entries.set(JSON.stringify(keys), { leaf: keys.at(-1), text: node.text, ref: "repo/" + file + ":" + line })
      } else if (ts.isObjectLiteralExpression(node)) {
        const seen = new Set()
        for (const item of node.properties) {
          if (!ts.isPropertyAssignment(item) || !ts.isStringLiteral(item.name) || seen.has(item.name.text))
            throw new Error("ambiguous JSON key")
          seen.add(item.name.text)
          visit(item.initializer, [...keys, item.name.text])
        }
      }
    }
    visit(sf.statements[0].expression, [])
    return entries
  }
}

const normalized = value => value.trim().toLowerCase()
function quote(text) {
  const value = text.replace(/[\s\p{Cc}\p{Cf}]+/gu, " ").trim()
  return "「" + (value.length > 48 ? value.slice(0, 47) + "…" : value) + "」"
}

function compare(source, target, questions) {
  const groups = new Map()
  for (const [key, a] of source.entries) {
    const b = target.entries.get(key)
    if (!b?.text.trim() || !a.text.trim()) continue
    const id = JSON.stringify([a.leaf, a.text])
    if (!groups.has(id)) groups.set(id, [])
    groups.get(id).push({ a, b })
  }
  for (const entries of groups.values()) {
    if (entries.length < 2 || !entries.some(({ a, b }) => a.changed || b.changed)) continue
    const values = new Set(entries.map(({ b }) => normalized(b.text)))
    if (values.size < 2) continue
    const sites = [], peers = []
    for (const { a, b } of entries) {
      for (const row of [a, b]) {
        if (row.changed) sites.push({ ref: row.ref })
        else peers.push(row.ref)
      }
    }
    const shown = new Map()
    for (const { b } of entries) {
      const key = normalized(b.text)
      if (!shown.has(key) || b.changed) shown.set(key, quote(b.text) + "（" + b.ref + "）")
    }
    const examples = [...shown.values()].slice(0, 3).join("、")
    const more = shown.size > 3 ? " ほか" + (shown.size - 3) + "種類" : ""
    questions.push({
      kind: "訳語",
      title: source.language + " と " + target.language + " の訳語の対応",
      fact: source.language + " では末尾のキーと文言 " + quote(entries[0].a.text) +
        " が同じです（" + entries.slice(0, 2).map(({ a }) => a.ref).join("、") + "）。" +
        target.language + " では " + examples + more + " に分かれています。",
      ask: "それぞれの表示箇所で同じ意味ですか。既存の用語にそろえる必要があるか確認してください。",
      sites,
      peers,
    })
  }
}

function analyze(repo, before, diff) {
  const groups = catalogs(diff)
  const questions = [], warnings = []
  if (groups.length) {
    const read = reader(repo), previous = reader(before)
    for (const group of groups) {
      const dictionaries = []
      for (const [language, file] of group) {
        try {
          const entries = read(file), old = previous(file)
          for (const [key, row] of entries) row.changed = old.get(key)?.text !== row.text
          dictionaries.push({ language, entries })
        } catch {
          warnings.push(file + " の訳語を比較できません。変更箇所を確認してください。")
        }
      }
      for (const a of dictionaries) for (const b of dictionaries) {
        if (a !== b) compare(a, b, questions)
      }
    }
  }
  return { questions, warnings }
}

if (require.main === module) {
  const [repo, before, diff] = process.argv.slice(2)
  process.stdout.write(JSON.stringify(analyze(repo, before, fs.readFileSync(diff, "utf8"))))
}
module.exports = analyze
module.exports.reader = reader
