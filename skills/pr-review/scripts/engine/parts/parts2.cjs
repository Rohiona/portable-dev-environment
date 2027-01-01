// 変更を「単位」に区切り、関係の強いものどうしを同じ担当にまとめ、担当ごとに「周りのコード」の頼みを作る（LLM なし）
// 使い方: DIRS=src,lambda,plugins node parts.cjs <コード> <差分> [担当の数] → JSON {units, groups:[{units:[番号], auto:[頼み], note:[つながり]}]}
"use strict"
const fs = require("fs"), path = require("path"), { ts, load } = require("../ast-try/lib.cjs"), L = load(process.argv[2]), DIFF = fs.readFileSync(process.argv[3], "utf8")
const tok = (s) => { let a = 0, n = 0; for (const c of s) c.charCodeAt(0) < 128 ? a++ : n++; return a / 3.5 + n * 0.9 }
// ---- 差分：ファイルごとの、変わった行（変更後の行番号）と量 ----
const D = {}, Z = {}; for (const s of DIFF.split(/^===== /m).slice(1)) { const [h, ...ls] = s.split("\n"), f = h.trim(), v = (D[f] = new Map()); let gone = 0; for (const l of ls) { const m = /^ *(\d+) ([+ ]) /.exec(l + " "); if (/^ {5}- /.test(l + " ")) gone += tok(l); else if (m) { if (m[2] === "+" || gone) v.set(+m[1], (m[2] === "+" ? tok(l) : 0) + gone); gone = 0 } } Z[f] = tok(s) }
const test = (f) => /(^|\/)(__tests__|testing|e2e|mocks?|stories)\/|\.(test|spec|stories)\./.test(f), SRC = L.srcs.filter((s) => !test(L.rel(s.fileName))), S = new Map(SRC.map((s) => [L.rel(s.fileName), s]))
const file = (n) => L.rel(n.getSourceFile().fileName), end = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.end).line + 1, name1 = (t) => L.nameOf(t).split(",")[0]
const hit = (v, a, b) => [...v.keys()].filter((x) => x >= a && x <= b), sum = (v, k) => k.reduce((s, x) => s + v.get(x), 0)
const hasFn = (t) => { let h = ts.isFunctionDeclaration(t) || ts.isClassDeclaration(t); if (!h) L.walk(t, (x) => { if (ts.isArrowFunction(x) || ts.isFunctionExpression(x)) h = true }); return h }
// ---- 単位に区切る。関数・部品は1つずつ。60行を超える部品は、中の関数・処理ごと。型・定数・2行以下の変更は、ファイルごとに1つにまとめる ----
const U = [], put = (u) => { U.push(u); return u }
const bodyOf = (d) => { const g = (x) => { if (!x) return; if (ts.isArrowFunction(x) || ts.isFunctionExpression(x)) return x.body; if (ts.isCallExpression(x)) return x.arguments.map(g).find(Boolean); if (ts.isParenthesizedExpression(x) || ts.isAsExpression(x) || ts.isSatisfiesExpression(x)) return g(x.expression) }; return ts.isFunctionDeclaration(d) ? d.body : ts.isVariableStatement(d) ? g(d.declarationList.declarations[0]?.initializer) : null }
for (const [f, v] of Object.entries(D)) {
  if (test(f) || !v.size || /\.(md|snap|svg|lock)$/.test(f)) continue
  const s = S.get(f), rest = []
  if (!s) { const k = [...v.keys()]; put({ file: f, name: path.basename(f), kind: "設定など", from: Math.min(...k), to: Math.max(...k), lines: k.length, w: sum(v, k), top: null }); continue }
  ts.forEachChild(s, (d) => {
    if (ts.isImportDeclaration(d)) return; const a = L.line(d), b = end(d), k = hit(v, a, b); if (!k.length) return
    const nm = name1(d), fn = L.isTop(d) && hasFn(d), base = { file: f, name: nm, kind: fn ? "関数" : "型・定数", from: a, to: b, lines: k.length, w: sum(v, k), top: L.isTop(d) ? d : null }
    if (!fn || k.length <= 2) return void rest.push(base)
    const body = b - a > 60 ? bodyOf(d) : null, inner = []
    if (body && ts.isBlock(body)) { const seen = new Set(); for (const st of body.statements) { const x = L.line(st), y = end(st), kk = hit(v, x, y); if (!kk.length) continue; kk.forEach((q) => seen.add(q)); const long = y - x >= 5 || kk.length >= 5; const n2 = ts.isVariableStatement(st) ? st.declarationList.declarations.map((q) => q.name.getText().replace(/\s+/g, " ").slice(0, 40)).join(",") : ts.isFunctionDeclaration(st) ? st.name?.text : ts.isReturnStatement(st) ? "return" : ts.isExpressionStatement(st) && ts.isCallExpression(st.expression) ? st.expression.expression.getText().slice(0, 30) : "処理"; inner.push({ ...base, inner: n2, from: x, to: y, lines: kk.length, w: sum(v, kk), long }) }
      const left = k.filter((q) => !seen.has(q)); if (left.length) inner.push({ ...base, inner: "引数など", from: left[0], to: left.at(-1), lines: left.length, w: sum(v, left), long: false }) }
    if (inner.length < 2) return void put(base)
    let cur = null; for (const i of inner) { if (cur && !i.long && !cur.long) { cur.inner += "・" + i.inner; cur.to = i.to; cur.lines += i.lines; cur.w += i.w } else { cur = put(i) } } })
  if (rest.length) { const n = [...new Set(rest.map((r) => r.name))]; put({ file: f, name: n.slice(0, 8).join("・") + (n.length > 8 ? ` ほか${n.length - 8}` : ""), kind: rest.some((r) => r.kind === "関数") ? "小さい変更" : "型・定数", from: Math.min(...rest.map((r) => r.from)), to: Math.max(...rest.map((r) => r.to)), lines: rest.reduce((s, r) => s + r.lines, 0), w: rest.reduce((s, r) => s + r.w, 0), top: null, tops: rest.map((r) => r.top).filter(Boolean) }) }
}
const topsOf = (u) => [...(u.top ? [u.top] : []), ...(u.tops ?? [])]
// ---- つながり：使う・使われる、触る表、送信 ----
const camel = (s) => s.replace(/_(\w)/g, (_, c) => c.toUpperCase()), users = new Map(), uses = new Map(), io = new Map(), tab = new Map(), add = (m, k, v) => (m.get(k) ?? m.set(k, new Set()).get(k)).add(v), word = new Map()
for (const s of SRC) L.walk(s, (n) => {
  const t = ts.isIdentifier(n) || ts.isCallExpression(n) || ts.isStringLiteralLike(n) ? L.top(n) : null; if (!t) return
  if (ts.isStringLiteralLike(n)) { if (n.text.length > 2 && n.text.length < 40) add(word, t, "'" + n.text); return }
  if (ts.isIdentifier(n)) { add(word, t, n.text); if (n.parent.name === n && !ts.isShorthandPropertyAssignment(n.parent)) return; for (const d of L.resolve(n)) if (d !== t) { add(users, d, t); add(uses, t, d) } return }
  const e = n.expression, nm = ts.isPropertyAccessExpression(e) ? e.name.text : ts.isIdentifier(e) ? e.text : "", a = n.arguments[0]
  const w = /^(insert|update|delete|insertInto|updateTable|deleteFrom|replaceInto)$/.test(nm), r = /^(from|selectFrom|innerJoin|leftJoin)$/.test(nm); let k = null
  if ((w || r) && a) { if (ts.isStringLiteralLike(a) && /^(insertInto|updateTable|deleteFrom|replaceInto|selectFrom|innerJoin|leftJoin)$/.test(nm)) k = camel(a.text.split(/ as | /)[0]); else if (ts.isPropertyAccessExpression(a) && /tables?$/i.test(a.expression.getText())) k = a.name.text }
  if (k) { add(tab, k, t); add(io, t, (w ? "書" : "読") + k); if (w) add(io, t, "書き込み") }
  if (nm === "fetch" || (nm === "send" && ts.isPropertyAccessExpression(e))) add(io, t, "送信") })
const chg = new Set(U.flatMap(topsOf)), eff = new Map(), acts = (t, d = 0) => { if (d > 2) return false; if (eff.has(t)) return eff.get(t); let r = io.get(t)?.has("書き込み") || io.get(t)?.has("送信") || false; if (!r) for (const u of uses.get(t) ?? []) if (!/\.tsx$/.test(file(u)) && acts(u, d + 1)) { r = true; break } if (d === 0 || r) eff.set(t, r); return r }
// ---- 似た処理：中で使う名前と文字列の重なり（よくある名前は軽く数える） ----
const FN = []; for (const s of SRC) ts.forEachChild(s, (d) => { if (L.isTop(d) && hasFn(d) && (word.get(d)?.size ?? 0) >= 8) FN.push(d) })
const df = new Map(); for (const t of FN) for (const w of word.get(t)) df.set(w, (df.get(w) ?? 0) + 1)
const idf = (w) => Math.log(FN.length / (df.get(w) ?? 1)), len = new Map(FN.map((t) => [t, Math.sqrt([...word.get(t)].reduce((s, w) => s + idf(w) ** 2, 0))]))
const like = (t) => { if (!len.has(t)) return []; const W = word.get(t), o = []; for (const x of FN) { if (x === t || chg.has(x)) continue; let d = 0; for (const w of word.get(x)) if (W.has(w)) d += idf(w) ** 2; const c = d / (len.get(t) * len.get(x) || 1); if (c >= 0.45) o.push([c, x]) } return o.sort((a, b) => b[0] - a[0]).slice(0, 2) }
// ---- 担当に分ける：ファイルをばらさず、関係の強いものからまとめる ----
U.forEach((u, i) => (u.n = i + 1)); const F = [...new Set(U.map((u) => u.file))], fu = new Map(F.map((f) => [f, U.filter((u) => u.file === f)])), wt = (f) => fu.get(f).reduce((s, u) => s + u.w + 80, 0), all = F.reduce((s, f) => s + wt(f), 0)
const K = +process.argv[4] || Math.max(2, Math.min(6, Math.round(Math.max(all / 7500, U.length / 14)))), cap = (all / K) * 1.15
const rel = (a, b) => { let w = path.dirname(a) === path.dirname(b) ? 0.5 : 0; const A = fu.get(a).flatMap(topsOf), B = fu.get(b).flatMap(topsOf); for (const x of A) for (const y of B) { if (uses.get(x)?.has(y) || uses.get(y)?.has(x)) w += 1; const ta = [...(io.get(x) ?? [])].filter((q) => /^[書読]./.test(q) && q !== "書き込み").map((q) => q.slice(1)), tb = new Set([...(io.get(y) ?? [])].map((q) => q.slice(1))); if (ta.some((q) => tb.has(q))) w += 0.5 } return w }
const R = new Map(); F.forEach((a, i) => F.slice(i + 1).forEach((b) => R.set(a + "|" + b, rel(a, b)))); const rl = (a, b) => R.get(a + "|" + b) ?? R.get(b + "|" + a) ?? 0
let G = F.map((f) => ({ f: [f], w: wt(f) })); const link = (a, b) => { let s = 0; for (const x of a.f) for (const y of b.f) s += rl(x, y); return s / Math.sqrt(a.f.length * b.f.length) }
for (;;) { let best = null; for (let i = 0; i < G.length; i++) for (let j = i + 1; j < G.length; j++) { if (G[i].w + G[j].w > cap) continue; const l = link(G[i], G[j]); if (l > 0 && (!best || l > best[0])) best = [l, i, j] } if (!best || G.length <= K) break; const [, i, j] = best; G[i] = { f: [...G[i].f, ...G[j].f], w: G[i].w + G[j].w }; G.splice(j, 1) }
while (G.length > K) { G.sort((a, b) => b.w - a.w); const x = G.pop(); let b = null; for (const g of G) { const s = (g.w + x.w <= cap ? 1000 : 0) + link(g, x) * 10 - g.w / all; if (!b || s > b[0]) b = [s, g] } b[1].f.push(...x.f); b[1].w += x.w }
G.sort((a, b) => F.indexOf(a.f[0]) - F.indexOf(b.f[0]))
// ---- 担当ごとの、周りのコードの頼みと、つながりの一覧 ----
const where = (t) => `${file(t)}:${L.line(t)}`, ref = (t) => `${path.basename(file(t))}:${name1(t)}`, named = (t) => name1(t) !== "(式)" && !name1(t).includes("{")
const likePairs = []
const groups = G.map((g) => {
  const us = U.filter((u) => g.f.includes(u.file)).sort((a, b) => a.n - b.n), T = [...new Set(us.flatMap(topsOf))], ask = [], note = [], seen = new Set(), def = (t, why) => { if (chg.has(t) || seen.has(t) || !named(t)) return; seen.add(t); ask.push([why, `def: ${ref(t)}`]) }
  for (const t of T) { const u = [...(users.get(t) ?? [])].filter((x) => !chg.has(x) && !(name1(x) === "(式)" && x.getSourceFile() === t.getSourceFile())); if (u.length && named(t)) { ask.push([1, `callers: ${ref(t)}`]); note.push(`\`${name1(t)}\`（${where(t)}）を使う、変えていない所：${u.slice(0, 6).map((x) => `\`${name1(x)}\`（${where(x)}）`).join("、")}${u.length > 6 ? ` ほか${u.length - 6}か所` : ""}`) } }
  for (const t of T) for (const [c, x] of like(t)) { likePairs.push([t, x, c]); def(x, 2); note.push(`\`${name1(t)}\`（${where(t)}）と似た、変えていない処理：\`${name1(x)}\`（${where(x)}。似ている度合い ${c.toFixed(2)}）`) }
  const tb = new Set(); for (const t of T) for (const x of io.get(t) ?? []) if (/^[書読]./.test(x) && x !== "書き込み") tb.add(x.slice(1))
  for (const k of [...tb].sort()) { const o = [...tab.get(k)].filter((t) => !chg.has(t)), w = o.filter((t) => io.get(t).has("書" + k)), r = o.filter((t) => !io.get(t).has("書" + k)); if (o.length) note.push(`表 \`${k}\` を触る、変えていない所：書くのは ${w.slice(0, 5).map((x) => `\`${name1(x)}\`（${where(x)}）`).join("、") || "なし"}、読むのは ${r.slice(0, 4).map((x) => `\`${name1(x)}\`（${where(x)}）`).join("、") || "なし"}${r.length > 4 ? ` ほか${r.length - 4}` : ""}`); if (T.some((t) => io.get(t)?.has("書" + k) || io.get(t)?.has("読" + k))) w.slice(0, 3).forEach((x) => def(x, 4)) }
  for (const t of T) for (const x of uses.get(t) ?? []) if (!chg.has(x) && hasFn(x)) def(x, !/\.tsx$/.test(file(x)) && acts(x) ? 3 : 5)
  return { units: us.map((u) => u.n), w: Math.round(g.w), auto: ask.map((x, i) => [...x, i]).sort((a, b) => a[0] - b[0] || a[2] - b[2]).map((x) => x[1]), note }
})
const result = { units: U.map(({ top, tops, long, ...u }) => ({ ...u, w: Math.round(u.w) })), groups }
// Reuse the existing program; a failed supplement must never drop the units or the diff.
if (process.argv.includes("--observations")) {
  result.observations = []
  result.warnings = []
  try {
    result.dry = require("./dry.cjs")(L, DIFF, S, likePairs, users)
  } catch {
    result.dry = { issues: [], warnings: ["重複候補を取得できません。差分と周辺の関数を確認してください。"] }
  }
  try {
    const { links, limited } = require("./related.cjs")(L, DIFF, S)
    result.related = links
    if (limited) result.warnings.push("関連箇所が上限に達しました。追加の参照先は batch で確認してください。")
  } catch {
    result.warnings.push("関連箇所を取得できません。差分と batch で確認してください。")
  }
  const beforeRoot = process.argv[process.argv.indexOf("--observations") + 1]
  let readBefore
  const before = (file) => {
    readBefore ??= require("./slice-before.cjs").createBeforeSource(beforeRoot)
    const { sf, gaps } = readBefore(file)
    if (gaps)
      result.warnings.push(`${file} を変更前と照合できません（${gaps[0]}）。`)
    return sf
  }
  for (const [moduleName, label] of [
    ["./ui-observations.cjs", "画面"],
    ["./union-use.cjs", "共有型"],
    ["./state-observations.cjs", "状態"],
    ["./http-observations.cjs", "HTTP応答"],
    ["./form-observations.cjs", "入力欄"],
    ["./parallel-use-observations.cjs", "値の経路と更新条件"],
    ["./format-guard-observations.cjs", "表示形式"],
    ["./initial-read-observations.cjs", "初回参照"],
    ["./interval-observations.cjs", "区間の比較"],
    ["./input-path-observations.cjs", "入力の経路"],
    ["./async-path-observations.cjs", "非同期処理"],
    ["./retry-observations.cjs", "失敗後の再利用"],
    ["./render-role-observations.cjs", "描画の責務"],
    ["./integration-observations.cjs", "設定と接続先"],
  ]) {
    try {
      for (const item of require(moduleName)(L, DIFF, { likePairs, before, warnings: result.warnings })) {
        result.observations.push({ ...item, focus: true })
      }
    } catch {
      result.warnings.push(label + "の補足の作成に失敗。元の差分を確認してください。")
    }
  }
}
process.stdout.write(JSON.stringify(result))
