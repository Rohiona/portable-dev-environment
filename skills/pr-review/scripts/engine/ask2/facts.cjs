// コードから事実の行を出す（LLM なし）。使い方: DIRS=src,lambda,plugins node facts.cjs <コード> <差分|-> [種類…]　→ JSON の行 [種類, 場所, 事実]
const fs = require("fs"), path = require("path"), { ts } = require("../ast-try/lib.cjs")
const [, , dir, diff, ...want] = process.argv
const on = (k) => !want.length || want.includes(k)
const isSrc = (f) => /\.(ts|tsx|mts|cts)$/.test(f) && !/(\.test\.|\.spec\.|__tests__|\/tests?\/|e2e|\.d\.ts$|stories)/.test(f)
const src = new Map()
{ const go = (d) => { for (const e of fs.readdirSync(path.join(dir, d), { withFileTypes: true }).sort((x, y) => (x.name < y.name ? -1 : 1))) { const f = path.posix.join(d, e.name); if (e.isDirectory()) { if (e.name !== "node_modules" && e.name !== "dist") go(f) } else if (e.isFile() && isSrc(f)) src.set(f, fs.readFileSync(path.join(dir, f), "utf8")) } }
  for (const d of (process.env.DIRS || "src").split(",")) if (fs.existsSync(path.join(dir, d))) go(d) }
let changed = null
if (diff && diff !== "-") { changed = new Map(); for (const s of fs.readFileSync(diff, "utf8").split(/^===== /m).slice(1)) { const v = new Set(); for (const m of s.matchAll(/^ *(\d+) \+ /gm)) v.add(+m[1]); changed.set(s.split("\n")[0].trim(), v) } }
const sfs = new Map()
for (const [f, t] of src) sfs.set(f, ts.createSourceFile(f, t, ts.ScriptTarget.Latest, true, f.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS))
const L = (sf, p) => sf.getLineAndCharacterOfPosition(p).line + 1
const hit = (f, sf, n) => {
  if (!changed) return true
  const s = changed.get(f)
  if (!s) return false
  for (let i = L(sf, n.getStart(sf)); i <= L(sf, n.getEnd()); i++) if (s.has(i)) return true
  return false
}
const each = (n, fn) => { const w = (x) => { fn(x); ts.forEachChild(x, w) }; w(n) }
const fnName = (n) => {
  let p = n
  while (p) {
    if (ts.isFunctionDeclaration(p) || ts.isMethodDeclaration(p)) return p.name ? p.name.getText() : "(無名)"
    if ((ts.isArrowFunction(p) || ts.isFunctionExpression(p)) && p.parent && (ts.isVariableDeclaration(p.parent) || ts.isPropertyAssignment(p.parent))) return p.parent.name.getText()
    p = p.parent
  }
  return "(ファイル直下)"
}
const short = (s, n = 90) => s.replace(/\s+/g, " ").slice(0, n)
const out = []
const say = (k, f, sf, n, t) => out.push([k, `${f}:${L(sf, n.getStart(sf))}`, t])

// ---- 1 失敗の行き先と状態
if (on("1")) for (const [f, sf] of sfs) each(sf, (n) => {
  if (ts.isTryStatement(n) && n.catchClause && hit(f, sf, n)) {
    const calls = []
    each(n.tryBlock, (x) => { if (ts.isCallExpression(x)) { const t = short(x.expression.getText(sf), 40); if (!/^(JSON|String|Number|Object|Array|Math|console)\b/.test(t)) calls.push(t) } })
    const thr = []
    const w = (x) => { if (ts.isThrowStatement(x)) thr.push(x); if (!ts.isFunctionLike(x)) ts.forEachChild(x, w) }
    w(n.catchClause.block)
    const v = n.catchClause.variableDeclaration && n.catchClause.variableDeclaration.name.getText(sf)
    const uses = v && new RegExp(`\\b${v}\\b`).test(n.catchClause.block.getText(sf))
    const last = n.catchClause.block.statements.at(-1)
    const kind = !thr.length ? "投げ直さず続ける" : last && ts.isThrowStatement(last) ? (thr.at(-1).expression.getText(sf) === v ? "投げ直す" : "別の例外に作り替える") : "条件つきで続ける"
    say("1 失敗", f, sf, n, `${fnName(n)}: try の呼び出し[${[...new Set(calls)].slice(0, 6).join(", ")}] → catch は「${kind}」${v && !uses ? "・元の例外を使っていない" : ""}`)
  }
  if (ts.isPropertyAssignment(n) && /^(status|state|phase)$/.test(n.name.getText(sf)) && hit(f, sf, n)) {
    const lits = []
    each(n.initializer, (x) => { if (ts.isStringLiteral(x) && !(x.parent && ts.isBinaryExpression(x.parent))) lits.push(x.text) })
    if (!lits.length) return
    let p = n.parent, inCatch = false, call = null
    while (p) { if (ts.isCatchClause(p)) inCatch = true; if (!call && ts.isCallExpression(p)) call = short(p.expression.getText(sf), 60); if (ts.isFunctionLike(p) && call) break; p = p.parent }
    if (call) say("1 状態", f, sf, n, `${fnName(n)}: ${n.name.getText(sf)} = ${lits.join(" / ")} を ${call} へ${inCatch ? "（失敗したとき）" : ""}`)
  }
})

// ---- 2 表ごとの絞り込み条件・秘密の値の行き先
if (on("2")) {
  const q = []
  for (const [f, sf] of sfs) each(sf, (n) => {
    if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) && /^(selectFrom|updateTable|deleteFrom)$/.test(n.expression.name.text) && n.arguments[0] && ts.isStringLiteralLike(n.arguments[0])) {
      const table = n.arguments[0].text.split(" ")[0]
      const cols = new Set()
      let p = n.parent
      while (p && (ts.isPropertyAccessExpression(p) || ts.isCallExpression(p))) {
        if (ts.isCallExpression(p) && ts.isPropertyAccessExpression(p.expression) && /^(where|whereRef|innerJoin|leftJoin|on|onRef)$/.test(p.expression.name.text))
          each(p, (x) => { if (ts.isStringLiteralLike(x) && /^([a-z_]+\.)?[a-z_]+$/.test(x.text)) cols.add(x.text.split(".").pop()) })
        p = p.parent
      }
      q.push({ f, sf, n, table, op: n.expression.name.text, cols })
    }
  })
  const by = {}
  for (const x of q) (by[x.table] ||= []).push(x)
  for (const [t, xs] of Object.entries(by)) {
    if (xs.length < 3) continue
    for (const c of ["organization_id", "team_id", "deleted_at"]) {
      const w = xs.filter((x) => x.cols.has(c)).length
      if (w / xs.length < 0.5 || w === xs.length) continue
      for (const x of xs) if (!x.cols.has(c) && hit(x.f, x.sf, x.n)) say("2 条件", x.f, x.sf, x.n, `${fnName(x.n)}: ${t} を引く ${xs.length} か所のうち ${w} か所は ${c} で絞るが、ここは絞らない（ここの条件: ${[...x.cols].join(", ") || "なし"}）`)
    }
  }
  const SEC = /(token|secret|password|credential|apikey|api_key|bearer|authorization|grant)/i
  for (const [f, sf] of sfs) each(sf, (n) => {
    if (!ts.isCallExpression(n) || !hit(f, sf, n)) return
    const c = n.expression.getText(sf)
    if (/^(console|logger|ctx\.logger|log)\.(log|info|warn|error|debug)$/.test(c)) {
      for (const a of n.arguments) {
        const names = []
        each(a, (x) => { if (ts.isShorthandPropertyAssignment(x)) names.push(x.name.text); if (ts.isIdentifier(x) && !ts.isShorthandPropertyAssignment(x.parent)) names.push(x.text) })
        const bad = [...new Set(names.filter((s) => SEC.test(s) || /^(body|record|event|payload|params|message|data|headers|response)$/.test(s)))]
        if (bad.length) say("2 記録", f, sf, n, `${fnName(n)}: 記録に ${bad.join(", ")} を渡す → ${short(a.getText(sf), 70)}`)
      }
    }
    if (/(^|\.)fetch$/.test(c) || /fetch/i.test(c)) {
      const t = n.getText(sf)
      if (/authorization/i.test(t)) say("2 宛先", f, sf, n, `${fnName(n)}: 認証の値を付けて ${short(n.arguments[0] ? n.arguments[0].getText(sf) : "", 70)} へ送る`)
    }
    if (/^sql\.(lit|raw)$/.test(c) && n.arguments[0] && !ts.isStringLiteralLike(n.arguments[0])) say("2 問い合わせ文", f, sf, n, `${fnName(n)}: 値をそのまま問い合わせ文へ → ${short(n.getText(sf), 70)}`)
  })
}

// ---- 3 同じ項目の決まり
if (on("3")) {
  const items = new Map()
  const put = (nm, f, sf, n, rule, where) => { if (!items.has(nm)) items.set(nm, []); items.get(nm).push({ f, sf, n, rule, where }) }
  const consts = new Map()
  for (const [f, sf] of sfs) each(sf, (n) => {
    if (ts.isVariableDeclaration(n) && n.initializer && ts.isIdentifier(n.name) && (ts.isRegularExpressionLiteral(n.initializer) || /^\d[\d_]*$/.test(n.initializer.getText(sf)) || /Schema$/.test(n.name.text))) consts.set(n.name.text, short(n.initializer.getText(sf), 80))
  })
  for (const [f, sf] of sfs) {
    const client = /^\s*["']use client["']/.test(sf.text) || /\.tsx$/.test(f)
    each(sf, (n) => {
      if (ts.isPropertyAssignment(n)) {
        const t = n.initializer.getText(sf).replace(/\s+/g, "")
        const nm = n.name.getText(sf).replace(/["']/g, "")
        if (/^z\.?(string|number|coerce|email|url)/.test(t) || /^z\.string/.test(t)) put(nm, f, sf, n, t.slice(0, 80), client ? "画面" : "入口")
        else if (/^(varchar|text|char|int|bigint|mediumtext|longtext)\(/.test(t)) put(nm, f, sf, n, t.replace(/\.(notNull|primaryKey|default.*)\(.*$/, ""), "DB")
        else if (/Schema(\.\w+\(.*\))?$/.test(t) && consts.has(t.split(".")[0])) put(nm, f, sf, n, `${t.slice(0, 40)} = ${consts.get(t.split(".")[0])}`, client ? "画面" : "入口")
      }
    })
  }
  for (const [nm, xs] of items) {
    const hits = xs.filter((x) => hit(x.f, x.sf, x.n))
    if (!hits.length || xs.length < 2) continue
    const rules = [...new Set(xs.map((x) => `${x.where}: ${x.rule}`))]
    if (rules.length < 2) continue
    say("3 決まり", hits[0].f, hits[0].sf, hits[0].n, `${nm} ｜ ${rules.slice(0, 6).join(" ｜ ")}`)
  }
}

// ---- 4 いつ・どこから読んだか
if (on("4")) for (const [f, sf] of sfs) each(sf, (n) => {
  if (!ts.isFunctionLike(n) || !n.body || !hit(f, sf, n)) return
  let p = n.parent
  let nested = false
  while (p) { if (ts.isFunctionLike(p) && p.body && !/x$/.test(f)) { nested = true; break } p = p.parent }
  if (!nested) {
    const reads = [], writes = []
    each(n.body, (x) => {
      if (!ts.isCallExpression(x)) return
      const t = x.expression.getText(sf)
      if (/^(kysely|db)\.query$/.test(t) || /^(get|find|fetch|load|read|resolve)[A-Z]\w*$/.test(t)) {
        let v = null, q = x.parent
        while (q && q !== n.body) { if (ts.isVariableDeclaration(q)) { v = short(q.name.getText(sf), 30); break } q = q.parent }
        let inTx = false
        q = x.parent
        while (q && q !== n.body) { if (ts.isCallExpression(q) && /\.transaction$/.test(q.expression.getText(sf))) inTx = true; q = q.parent }
        if (v && !inTx) reads.push([x, t, v])
      }
      if (/\.transaction$/.test(t)) writes.push(x)
      if (/^db\.(insert|update|delete)$/.test(t)) writes.push(x)
    })
    for (const w of writes) {
      const used = reads.filter(([x, , v]) => x.getStart(sf) < w.getStart(sf) && v.replace(/[{}[\]\s]/g, "").split(",").some((id) => new RegExp(`\\b${id.split(":").pop()}\\b`).test(w.getText(sf))))
      if (used.length) say("4 読み", f, sf, w, `${fnName(n)}: 書き込みの中で、外で読んだ値を使う → ${used.map(([, t, v]) => `${v}（${t}）`).join(", ")}`)
    }
  }
  if (/x$/.test(f) && n.modifiers && n.modifiers.some((q) => q.kind === ts.SyntaxKind.AsyncKeyword)) {
    let first = Infinity, awaited = ""
    const w = (x) => { if (ts.isAwaitExpression(x) && x.getStart(sf) < first) { first = x.getStart(sf); awaited = short(x.expression.getText(sf), 40) } if (x === n.body || !ts.isFunctionLike(x)) ts.forEachChild(x, w) }
    w(n.body)
    if (first < Infinity) {
      const cs = []
      each(n.body, (x) => {
        if (ts.isCallExpression(x) && x.getStart(sf) > first) {
          const t = x.expression.getText(sf)
          if (/^(props\.)?on[A-Z]\w*$/.test(t) || /^(close|dismiss|hide)[A-Z]?\w*$/.test(t) || (/^set[A-Z]/.test(t) && x.arguments[0] && /^(null|undefined|"")$/.test(x.arguments[0].getText(sf)))) cs.push(`${t}(${x.arguments.map((a) => short(a.getText(sf), 15)).join(", ")})`)
        }
      })
      if (cs.length) say("4 待ち", f, sf, n, `${fnName(n)}: ${awaited} を待った後に ${[...new Set(cs)].join(", ")} を呼ぶ`)
    }
  }
})

// ---- 5 比べ方
if (on("5")) {
  const varchar = new Map()
  for (const [f, sf] of sfs) if (/drizzle\/tables/.test(f)) for (const r of sf.text.matchAll(/(\w+): varchar\("(\w+)"/g)) varchar.set(r[2], r[1])
  const nameOf = (e) => { while (ts.isNonNullExpression(e) || ts.isParenthesizedExpression(e) || ts.isAsExpression(e)) e = e.expression; if (ts.isPropertyAccessExpression(e)) return e.name.text; if (ts.isIdentifier(e)) return e.text; return null }
  const full = (e, sf) => short(e.getText(sf), 40)
  const sqlUse = new Map(), codeUse = new Map()
  const key = (t) => t.replace(/^params\./, "").replace(/\?/g, "")
  for (const [f, sf] of sfs) each(sf, (n) => {
    if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) && /^(where|on)$/.test(n.expression.name.text) && n.arguments.length === 3 && ts.isStringLiteralLike(n.arguments[0]) && ts.isStringLiteralLike(n.arguments[1]) && /^(=|in)$/.test(n.arguments[1].text)) {
      const col = n.arguments[0].text.split(".").pop()
      if (!varchar.has(col) || ts.isStringLiteralLike(n.arguments[2])) return
      const k = key(full(n.arguments[2], sf))
      if (!sqlUse.has(k)) sqlUse.set(k, []); sqlUse.get(k).push([f, sf, n, col])
    }
    if (ts.isBinaryExpression(n) && /^(===|!==)$/.test(n.operatorToken.getText(sf))) for (const e of [n.left, n.right]) {
      const o = e === n.left ? n.right : n.left
      if (o.kind === ts.SyntaxKind.NullKeyword || o.getText(sf) === "undefined" || ts.isNumericLiteral(o) || ts.isTypeOfExpression(e) || ts.isTypeOfExpression(o)) continue
      if (!nameOf(e)) continue
      const k = key(full(e, sf))
      if (!codeUse.has(k)) codeUse.set(k, []); codeUse.get(k).push([f, sf, n])
    }
    if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) && /^(includes|has|get|indexOf)$/.test(n.expression.name.text) && n.arguments[0] && nameOf(n.arguments[0])) {
      const k = key(full(n.arguments[0], sf))
      if (!codeUse.has(k)) codeUse.set(k, []); codeUse.get(k).push([f, sf, n])
    }
    // 見出しから取った値の完全一致
    if (ts.isVariableDeclaration(n) && n.initializer && /headers\.get\(/.test(n.initializer.getText(sf)) && !/toLowerCase|toUpperCase/.test(n.initializer.getText(sf)) && ts.isIdentifier(n.name) && hit(f, sf, n)) {
      const id = n.name.text
      const fnBody = (() => { let p = n.parent; while (p && !ts.isFunctionLike(p)) p = p.parent; return p })()
      if (fnBody) each(fnBody, (x) => { if (ts.isBinaryExpression(x) && /^(===|!==)$/.test(x.operatorToken.getText(sf)) && [x.left, x.right].some((e) => e.getText(sf) === id) && ![x.left, x.right].some((e) => e.kind === ts.SyntaxKind.NullKeyword)) say("5 比べ方", f, sf, x, `${fnName(x)}: ${short(n.initializer.getText(sf), 50)} の値を、大文字と小文字を区別して比べる → ${short(x.getText(sf), 60)}`) })
    }
  })
  for (const [k, qs] of sqlUse) {
    const cs = codeUse.get(k)
    if (!cs) continue
    const touched = [...qs, ...cs].filter(([f, sf, n]) => hit(f, sf, n))
    // 同じファイルの中で両方あるものだけ
    const same = cs.filter(([f]) => qs.some(([g]) => g === f) || true)
    if (!touched.length || !same.length) continue
    const [f, sf, n] = touched[0]
    say("5 比べ方", f, sf, n, `${k}: 問い合わせ文では ${qs[0][3]} 列と比べる（${qs.length}か所・大文字と小文字を区別しない）、コードでは完全一致で比べる（${cs.length}か所: ${cs.slice(0, 2).map(([g, s, m]) => `${g.split("/").pop()}:${L(s, m.getStart(s))} ${short(m.getText(s), 45)}`).join(" / ")}）`)
  }
}


// ---- 追加の種類
const sideOf = (f) => (/\.tsx$/.test(f) || /^\s*["']use client["']/.test(src.get(f) || "")) ? "画面" : /^(?:src\/(app\/api|utils\/server|app\/.*route\.ts)|firebase\/(?:api|functions)\/|packages\/app\/src\/|web\/[^/]+\/src\/(?:app\/api|utils\/server)\/)/.test(f) ? "サーバー" : /^(?:lambda|aws\/functions)\//.test(f) ? "Lambda" : /^plugins\//.test(f) ? "プラグイン" : "共通"
// 3b 片側だけで使う検査・上限
if (on("3b")) {
  const defs = []
  for (const [f, sf] of sfs) for (const st of sf.statements) {
    if (ts.isVariableStatement(st)) for (const d of st.declarationList.declarations) {
      if (!ts.isIdentifier(d.name) || !d.initializer) continue
      const nm = d.name.text, t = d.initializer.getText(sf)
      const isRule = ts.isRegularExpressionLiteral(d.initializer) || (/^[A-Z][A-Z0-9_]+$/.test(nm) && /^(\d[\d_]*|\[\s*["'].*|new Set\(.*)$/s.test(t) && /(MAX|MIN|LIMIT|LENGTH|SIZE|PATTERN|RESERVED|ALLOWED|REGEX)/.test(nm)) || (/^(validate|assert|isValid|check)[A-Z]/.test(nm) && (ts.isArrowFunction(d.initializer) || ts.isFunctionExpression(d.initializer)))
      if (isRule) defs.push({ f, sf, n: d, nm, t: short(t, 50) })
    }
    if (ts.isFunctionDeclaration(st) && st.name && /^(validate|assert|isValid|check)[A-Z]/.test(st.name.text)) defs.push({ f, sf, n: st, nm: st.name.text, t: "関数" })
  }
  const uses = new Map(defs.map((d) => [d, []]))
  const byName = new Map()
  for (const d of defs) { if (!byName.has(d.nm)) byName.set(d.nm, []); byName.get(d.nm).push(d) }
  for (const [f, sf] of sfs) {
    const imported = new Map()
    for (const st of sf.statements) if (ts.isImportDeclaration(st) && st.importClause && st.importClause.namedBindings && ts.isNamedImports(st.importClause.namedBindings)) for (const e of st.importClause.namedBindings.elements) imported.set(e.name.text, st.moduleSpecifier.text)
    each(sf, (n) => {
      if (!ts.isIdentifier(n) || !byName.has(n.text)) return
      if (n.parent && (ts.isImportSpecifier(n.parent) || (ts.isVariableDeclaration(n.parent) && n.parent.name === n) || (ts.isFunctionDeclaration(n.parent) && n.parent.name === n) || (ts.isPropertyAccessExpression(n.parent) && n.parent.name === n) || (ts.isPropertyAssignment(n.parent) && n.parent.name === n))) return
      for (const d of byName.get(n.text)) {
        const mod = imported.get(n.text)
        const base = d.f.replace(/\.(ts|tsx)$/, "").replace(/\/index$/, "").split("/").pop()
        if (d.f === f && !mod) uses.get(d).push(f)
        else if (mod && mod.replace(/\/index$/, "").split("/").pop() === base) uses.get(d).push(f)
      }
    })
  }
  // 同じファイルの中だけで使う値は、それを使う関数の使われ方で見る（1段だけたどる）
  for (const d of defs) {
    if (!hit(d.f, d.sf, d.n)) continue
    let us = uses.get(d)
    let via = ""
    if (us.every((u) => u === d.f)) {
      const holders = defs.filter((e) => e !== d && e.f === d.f && new RegExp(`\\b${d.nm}\\b`).test(e.n.getText(e.sf)))
      if (holders.length) { us = holders.flatMap((h) => uses.get(h).filter((u) => u !== h.f)); via = `（${holders.map((h) => h.nm).join(", ")} を通して）` }
    }
    const sides = {}
    for (const u of us) if (u !== d.f || sideOf(d.f) !== "共通") sides[sideOf(u)] = (sides[sideOf(u)] || 0) + 1
    const ks = Object.keys(sides).filter((k) => k !== "共通")
    if (ks.length === 1 && ks[0] !== "プラグイン" && !/^plugins\//.test(d.f)) say("3b 片側の決まり", d.f, d.sf, d.n, `${d.nm} = ${d.t}: 使うのは${ks[0]}だけ（${sides[ks[0]]}か所）${via}`)
  }
}
// 1c 成功かどうかを決める関数が読まない項目
if (on("1c")) {
  const types = new Map()
  for (const [f, sf] of sfs) each(sf, (n) => { if (ts.isTypeAliasDeclaration(n) && ts.isTypeLiteralNode(n.type)) types.set(n.name.text, { f, sf, n }) })
  const leaves = (lit, sf, pre = "") => lit.members.filter(ts.isPropertySignature).flatMap((m) => { const nm = pre + m.name.getText(sf); if (m.type && ts.isTypeLiteralNode(m.type)) return leaves(m.type, sf, nm + "."); const tt = m.type ? m.type.getText(sf) : ""; const r = /^(?:Omit|Pick|Readonly)?<?(\w+)/.exec(tt.replace(/\s+/g, "")); const om = [...tt.matchAll(/"(\w+)"/g)].map((x) => x[1]); const ref = m.type && (ts.isTypeReferenceNode(m.type) || ts.isIntersectionTypeNode(m.type)) && r && types.get(r[1]); if (ref && pre.split(".").length < 3) return leaves(ref.n.type, ref.sf, nm + ".").filter(([k]) => !om.includes(k.split(".").pop())); return [[nm, short(tt, 30)]] })
  for (const [f, sf] of sfs) each(sf, (n) => {
    if (!ts.isFunctionLike(n) || !n.body || !n.parameters.length || !hit(f, sf, n)) return
    const ret = n.type ? n.type.getText(sf) : ""
    const nm = fnName(n)
    if (!(ret === "boolean" || /^(is|has|needs|should|can|must)[A-Z]/.test(nm))) return
    for (const p of n.parameters) {
      const t = p.type && types.get(p.type.getText(sf).replace(/^Readonly<(.*)>$/, "$1"))
      if (!t) continue
      const ls = leaves(t.n.type, t.sf)
      if (ls.length < 4) continue
      const body = n.body.getText(sf)
      const un = ls.filter(([k, ty]) => /(number|Array|\[\]|boolean)/.test(ty) && !new RegExp(`\\b${k.split(".").pop()}\\b`).test(body)).map(([k]) => k)
      const rd = ls.filter(([k]) => new RegExp(`\\b${k.split(".").pop()}\\b`).test(body)).map(([k]) => k)
      if (rd.length && un.length) say("1c 読まない項目", f, sf, n, `${nm}: ${p.type.getText(sf)} のうち ${rd.join(", ")} だけで決める。読まない項目: ${un.join(", ")}`)
    }
  })
}
// 2c 認証の値を付ける通信（包む関数も）
if (on("2c")) for (const [f, sf] of sfs) each(sf, (n) => {
  if (ts.isPropertyAssignment(n) && /^["']?authorization["']?$/i.test(n.name.getText(sf)) && hit(f, sf, n)) {
    let p = n.parent
    while (p && !(ts.isCallExpression(p) && p.arguments.length)) p = p.parent
    if (p) say("2c 宛先", f, sf, n, `${fnName(n)}: 認証の値（${short(n.initializer.getText(sf), 45)}）を付けて ${short(p.arguments[0].getText(sf), 80)} へ（${short(p.expression.getText(sf), 30)}）`)
  }
})
// 4c 外部を待った後に書く／4d 件数の位置で一覧をたどる
if (on("4c")) {
  const ext = new Set(), wr = new Set(), rd = new Set()
  const decl = (n) => (ts.isVariableDeclaration(n) && n.initializer && (ts.isArrowFunction(n.initializer) || ts.isFunctionExpression(n.initializer)) && ts.isIdentifier(n.name)) ? [n.name.text, n.initializer] : ts.isFunctionDeclaration(n) && n.name && n.body ? [n.name.text, n] : null
  const fns = []
  for (const [f, sf] of sfs) if (!/\.tsx$/.test(f)) each(sf, (n) => { const d = decl(n); if (d) fns.push([f, sf, d[0], d[1]]) })
  for (const [f, sf, nm, fn] of fns) each(fn, (x) => {
    if (!ts.isCallExpression(x)) return
    const t = x.expression.getText(sf)
    if (/^fetch$/.test(t) || /client\.send$/.test(t)) ext.add(nm)
    if (/^(kysely|db)\.query$/.test(t)) rd.add(nm)
    if (/\.transaction$/.test(t) || /^(db|tx)\s*\.(insert|update|delete)$/.test(t.replace(/\s+/g, "")) || /\.(insertInto|updateTable|deleteFrom)$/.test(t)) wr.add(nm)
  })
  for (let i = 0; i < 2; i++) for (const [f, sf, nm, fn] of fns) each(fn, (x) => { if (ts.isCallExpression(x) && ts.isIdentifier(x.expression)) { const c = x.expression.text; if (ext.has(c)) ext.add(nm); if (rd.has(c) && !wr.has(c)) rd.add(nm) } })
  for (const [f, sf, nm, fn] of fns) {
    if (!hit(f, sf, fn)) continue
    const evs = []
    each(fn, (x) => {
      if (!ts.isCallExpression(x)) return
      const t = x.expression.getText(sf).replace(/\s+/g, "")
      const id = ts.isIdentifier(x.expression) ? x.expression.text : null
      let inAwait = false, q = x.parent
      while (q && q !== fn) { if (ts.isAwaitExpression(q)) inAwait = true; q = q.parent }
      if (id && ext.has(id) && inAwait) evs.push([x.getStart(sf), "外部", id])
      else if (id && wr.has(id)) evs.push([x.getStart(sf), "書", id])
      else if (id && rd.has(id)) evs.push([x.getStart(sf), "読", id])
      else if (/^(kysely|db)\.query$/.test(t)) evs.push([x.getStart(sf), "読", "読み取り用の接続"])
      else if (/\.transaction$/.test(t) || /\.(insertInto|updateTable|deleteFrom)$/.test(t)) evs.push([x.getStart(sf), "書", t.split(".").pop()])
    })
    evs.sort((a, b) => a[0] - b[0])
    const e = evs.find((x) => x[1] === "外部"), w = evs.filter((x) => x[1] === "書"), r = evs.find((x) => x[1] === "読")
    if (e && w.some((x) => x[0] > e[0])) say("4c 待ち", f, sf, fn, `${nm}: 外部への通信（${e[2]}）を待った後に書き込む（${[...new Set(w.filter((x) => x[0] > e[0]).map((x) => x[2]))].join(", ")}）`)
    if (r && w.some((x) => x[0] > r[0])) say("4c 読み", f, sf, fn, `${nm}: ${r[2]} で読んでから書き込む（${[...new Set(w.filter((x) => x[0] > r[0]).map((x) => x[2]))].join(", ")}）`)
  }
  for (const [f, sf] of sfs) each(sf, (n) => {
    if ((ts.isForStatement(n) || ts.isWhileStatement(n) || ts.isDoStatement(n)) && hit(f, sf, n)) {
      const t = n.getText(sf)
      if (/await/.test(t) && /\b(page|offset)\b/.test(t) && /(page|offset)\s*(\+\+|\+=)|(page|offset)\s*=\s*\w+\s*\+/.test(t)) say("4d 位置でたどる", f, sf, n, `${fnName(n)}: 件数の位置（page・offset）を進めながら一覧を取る`)
    }
  })
}
// 5c 問い合わせ文で当てた値を、入力の表記のまま保存する／5d 文字列にして比べる
if (on("5c")) for (const [f, sf] of sfs) each(sf, (n) => {
  if (ts.isBinaryExpression(n) && /^(===|!==)$/.test(n.operatorToken.getText(sf)) && /JSON\.stringify\(/.test(n.left.getText(sf)) && /JSON\.stringify\(/.test(n.right.getText(sf)) && hit(f, sf, n)) say("5d 文字列で比べる", f, sf, n, `${fnName(n)}: ${short(n.getText(sf), 90)}（キーの順番が違うと不一致になる）`)
  if (!ts.isFunctionLike(n) || !n.body || !hit(f, sf, n)) return
  let p = n.parent
  while (p) { if (ts.isFunctionLike(p) && p.body) return; p = p.parent }
  const alias = new Map()
  each(n.body, (x) => { if (ts.isVariableDeclaration(x) && ts.isIdentifier(x.name) && x.initializer) { const ids = []; each(x.initializer, (y) => { if (ts.isPropertyAccessExpression(y) && !(y.parent && ts.isPropertyAccessExpression(y.parent))) ids.push(y.getText(sf)) ; }); alias.set(x.name.text, ids) } })
  const roots = (e) => { const t = e.getText(sf); return ts.isIdentifier(e) && alias.has(t) ? [t, ...alias.get(t)] : [t] }
  const matched = new Set()
  const calls = []
  each(n.body, (x) => {
    if (!ts.isCallExpression(x)) return
    if (ts.isPropertyAccessExpression(x.expression) && x.expression.name.text === "where" && x.arguments.length === 3 && /^["'](=|in)["']$/.test(x.arguments[1].getText(sf))) for (const r of roots(x.arguments[2])) matched.add(r)
    if (ts.isIdentifier(x.expression)) for (const a of x.arguments) if (ts.isIdentifier(a) && alias.has(a.text)) calls.push([x.expression.text, a.text])
  })
  // 同じファイルの関数へ渡した値が、そこで in / = に使われるか
  for (const [c, a] of calls) each(sf, (y) => { if (ts.isVariableDeclaration(y) && y.name.getText(sf) === c && y.initializer && /\.where\([^)]*,\s*["'](in|=)["']/.test(y.initializer.getText(sf)) && y.initializer.parameters && y.initializer.parameters.some((q) => new RegExp(`["'](in|=)["'],\\s*${q.name.getText(sf)}\\b`).test(y.initializer.getText(sf)) && q.name.getText(sf) === a)) for (const r of [a, ...alias.get(a)]) matched.add(r) })
  each(n.body, (x) => {
    if (ts.isPropertyAssignment(x)) {
      const m = /^JSON\.stringify\((.+)\)$/s.exec(x.initializer.getText(sf))
      if (m && matched.has(m[1])) say("5c 表記", f, sf, x, `${fnName(x)}: ${m[1]} は問い合わせ文で行に当てているが、保存するのは入力の表記のまま（${x.name.getText(sf)}）`)
    }
  })
})


// 1d .catch( ) の行き先
if (on("1d")) for (const [f, sf] of sfs) each(sf, (n) => {
  if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) && n.expression.name.text === "catch" && n.arguments[0] && hit(f, sf, n)) {
    const h = n.arguments[0], t = h.getText(sf)
    const body = ts.isFunctionLike(h) ? h : null
    let thr = false
    if (body) each(body, (x) => { if (ts.isThrowStatement(x)) thr = true })
    const kind = !body ? `関数 ${short(t, 30)} に渡す` : thr ? "投げる" : /=>\s*(undefined|null|\{\s*\}|\[\s*\])\s*$/.test(t) ? "黙って捨てる" : "記録などをして続ける"
    say("1d .catch", f, sf, n, `${fnName(n)}: ${short(n.expression.expression.getText(sf), 90)} の失敗は「${kind}」`)
  }
})
// 1e 要求のヘッダーで応答が変わるのに Vary が無い
if (on("1e")) for (const [f, sf] of sfs) {
  if (!/route\.ts$/.test(f) || !/["']cache-control["']/i.test(sf.text)) continue
  const hs = new Set()
  each(sf, (n) => { if (ts.isCallExpression(n) && /headers\.get$/.test(n.expression.getText(sf)) && n.arguments[0] && /request|req\b/.test(n.expression.getText(sf))) hs.add(n.arguments[0].getText(sf)) })
  const bad = [...hs].filter((h) => !/authorization|origin|if-none-match|host/i.test(h))
  if (bad.length && !/vary/i.test(sf.text) && (!changed || changed.has(f))) say("1e 応答の鍵", f, sf, sf.statements[0], `応答をためる指定があり、要求の ${bad.join(", ")} を読むが、Vary を付けていない`)
}

// 6 画面の途中の状態
if (on("6")) {
  const comp = new Map()
  for (const [f, sf] of sfs) if (/\.tsx$/.test(f)) each(sf, (n) => { if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && /^[A-Z]/.test(n.name.text) && n.initializer && /=>/.test(n.initializer.getText(sf))) comp.set(n.name.text, { f, sf, n }) })
  for (const [f, sf] of sfs) if (/\.tsx$/.test(f)) each(sf, (n) => {
    if (ts.isJsxAttribute(n) && n.name.getText(sf) === "fallback" && n.initializer && hit(f, sf, n)) each(n.initializer, (x) => {
      if (ts.isJsxSelfClosingElement(x) || ts.isJsxOpeningElement(x)) {
        const c = comp.get(x.tagName.getText(sf))
        if (!c) return
        const ops = []
        each(c.n, (y) => { if (ts.isJsxAttribute(y) && /^on(Click|Change|Submit|Press)/.test(y.name.getText(c.sf))) ops.push(y.name.getText(c.sf)) })
        if (ops.length) say("6 仮画面", f, sf, n, `読み込み中の仮画面 ${x.tagName.getText(sf)} に、操作できる部品が ${ops.length} 個ある（本物に差し替わると入力は消える）`)
      }
    })
    if (ts.isJsxAttribute(n) && /^(open|isOpen|show)$/.test(n.name.getText(sf)) && n.initializer) {
      const m = /^\{!!(\w+)\}$|^\{(\w+) !== (?:null|undefined)\}$/.exec(n.initializer.getText(sf))
      const el = n.parent.parent.parent
      if (m && hit(f, sf, el)) { const v = m[1] || m[2]; const inner = el.getText(sf).split(new RegExp(`\\b${v}\\b`)).length - 1; if (inner > 1) say("6 閉じる途中", f, sf, n, `${n.parent.parent.tagName.getText(sf)} は ${v} が空になると閉じる。中身も ${v} を ${inner - 1} か所で使う（閉じる動きの間は空のまま描かれる）`) }
    }
    // 7 名前の無い操作
    if ((ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n)) && hit(f, sf, n)) {
      const op = ts.isJsxElement(n) ? n.openingElement : n
      const tag = op.tagName.getText(sf)
      const at = op.attributes.properties.filter(ts.isJsxAttribute).map((a) => a.name.getText(sf))
      if (/^(button|IconButton|Button|Switch|Checkbox|ToggleSwitch|input)$/.test(tag) && !at.some((a) => /^(aria-label|aria-labelledby|label|title|id|children)$/.test(a))) {
        const kids = ts.isJsxElement(n) ? n.children.filter((c) => !(ts.isJsxText(c) && !c.text.trim())) : []
        const text = kids.some((c) => ts.isJsxText(c) || (ts.isJsxExpression(c) && !/Icon/.test(c.getText(sf))) || (ts.isJsxElement(c) && !/Icon/.test(c.openingElement.tagName.getText(sf))))
        if (!text) say("7 名前なし", f, sf, n, `${tag} に読み上げ用の名前が無い（中身は ${kids.map((k) => short(k.getText(sf), 25)).join(" ") || "なし"}）`)
      }
    }
  })
}
// 8 型と検証の項目の差
if (on("8")) {
  const ty = new Map(), zo = new Map()
  for (const [f, sf] of sfs) each(sf, (n) => {
    if (ts.isTypeAliasDeclaration(n)) { const ks = []; const w = (t) => { if (ts.isTypeLiteralNode(t)) t.members.forEach((m) => m.name && ks.push(m.name.getText(sf))); else if (ts.isIntersectionTypeNode(t)) t.types.forEach(w) }; w(n.type); if (ks.length > 1) ty.set(n.name.text, { f, sf, n, ks }) }
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && /Schema$/.test(n.name.text) && n.initializer) { let o = null; each(n.initializer, (x) => { if (!o && ts.isCallExpression(x) && /z\s*\.object$/.test(x.expression.getText(sf)) && x.arguments[0] && ts.isObjectLiteralExpression(x.arguments[0])) o = x.arguments[0] }); if (o) zo.set(n.name.text, { f, sf, n, ks: o.properties.map((q) => q.name && q.name.getText(sf)).filter(Boolean) }) }
  })
  for (const [nm, t] of ty) {
    const z = zo.get(nm + "Schema")
    if (!z || !(hit(t.f, t.sf, t.n) || hit(z.f, z.sf, z.n))) continue
    const a = t.ks.filter((k) => !z.ks.includes(k)), b = z.ks.filter((k) => !t.ks.includes(k))
    if (a.length || b.length) say("8 型と検証", t.f, t.sf, t.n, `型 ${nm} と ${nm}Schema（${z.f.split("/").pop()}）の項目が違う。型だけ: ${a.join(", ") || "なし"}／検証だけ: ${b.join(", ") || "なし"}`)
  }
}

// 5e 新しい文字の主キー・一意の列
if (on("5e")) for (const [f, sf] of sfs) if (/drizzle\/tables/.test(f)) each(sf, (n) => {
  if (ts.isPropertyAssignment(n) && /^varchar\(/.test(n.initializer.getText(sf)) && /\.primaryKey\(|\.unique\(/.test(n.initializer.getText(sf)) && hit(f, sf, n)) say("5e 鍵の列", f, sf, n, `${n.name.getText(sf)}: ${short(n.initializer.getText(sf), 60)} を鍵にする。照合の指定が無い（大文字と小文字の違いだけの値は同じ行になる）`)
})
// 3c 入口の決まりと、そこへ送る画面の検査
if (on("3c")) for (const [f, sf] of sfs) if (/\.tsx$/.test(f)) each(sf, (n) => {
  if (!ts.isCallExpression(n) || n.expression.getText(sf) !== "fetch" || !n.arguments[0] || !hit(f, sf, n)) return
  const m = /^["'`](\/api\/[^"'`?$]*)/.exec(n.arguments[0].getText(sf))
  if (!m || !/method:\s*[^,}]*["'](POST|PUT|PATCH)/.test(n.getText(sf))) return
  const dir = "src/app" + m[1].replace(/\/$/, "")
  const rf = [...sfs.keys()].filter((g) => g.startsWith(dir + "/") && !g.slice(dir.length + 1).includes("/"))
  const rules = []
  for (const g of rf) each(sfs.get(g), (x) => {
    if (ts.isPropertyAssignment(x)) { const t = x.initializer.getText(sfs.get(g)).replace(/\s+/g, ""); if (/^z\.string/.test(t) && /\.(max|min|regex|refine|email|url)\(/.test(t)) rules.push([x.name.getText(sfs.get(g)), t.slice(1).replace(/^\.string\(\)/, "").slice(0, 70)]) }
  })
  if (!rules.length) return
  const seen = sf.text
  const rows = [...new Map(rules).entries()].map(([k, r]) => {
    const chk = [...seen.matchAll(new RegExp(`if \\([^\\n]*\\b${k}\\b[^\\n]*`, "g"))].map((q) => short(q[0], 60))
    return `${k}（入口: ${r}／画面の検査: ${chk[0] || "なし"}）`
  })
  say("3c 画面と入口", f, sf, n, `${m[1]} へ送る画面。${rows.join("、")}`)
})
// 9 同じ型の入力を2つ以上受け取る関数の、溜める変数ごとの出どころ
if (on("9")) {
  const types = new Map()
  for (const [f, sf] of sfs) each(sf, (n) => { if (ts.isTypeAliasDeclaration(n) && ts.isTypeLiteralNode(n.type)) types.set(n.name.text, { sf, n }) })
  for (const [f, sf] of sfs) each(sf, (n) => {
    if (!ts.isFunctionLike(n) || !n.body || !hit(f, sf, n)) return
    const ins = []
    for (const p of n.parameters) {
      if (!p.type) continue
      const lit = ts.isTypeLiteralNode(p.type) ? { sf, n: { type: p.type } } : types.get(p.type.getText(sf).replace(/^Readonly<(.*)>$/, "$1"))
      if (lit) for (const m of lit.n.type.members) { if (ts.isPropertySignature(m) && m.type) ins.push([m.name.getText(lit.sf), m.type.getText(lit.sf)]) }
      else ins.push([p.name.getText(sf), p.type.getText(sf)])
    }
    const by = {}
    for (const [k, t] of ins) if (/Array<|\[\]|Map<|Set</.test(t) && !/^(ReadonlyArray|Array)<(string|number)>$|^string\[\]$/.test(t)) (by[t] ||= []).push(k)
    for (const [t, ks] of Object.entries(by)) {
      if (ks.length < 2) continue
      const src2 = new Map()
      each(n.body, (x) => {
        if (ts.isVariableDeclaration(x) && ts.isIdentifier(x.name) && x.initializer) { const g = x.initializer.getText(sf); const h = ks.filter((k) => new RegExp(`\\b${k}\\b`).test(g)); if (h.length) src2.set(x.name.text, new Set(h)) }
        if (ts.isForOfStatement(x)) { const h = ks.filter((k) => new RegExp(`\\b${k}\\b`).test(x.expression.getText(sf))); if (h.length) each(x.statement, (y) => { if (ts.isCallExpression(y) && ts.isPropertyAccessExpression(y.expression) && /^(set|push|add)$/.test(y.expression.name.text)) { const v = y.expression.expression.getText(sf); if (!src2.has(v)) src2.set(v, new Set()); h.forEach((q) => src2.get(v).add(q)) } }) }
      })
      if (src2.size) say("9 見た入力", f, sf, n, `${fnName(n)} は同じ型（${short(t, 30)}）の ${ks.join("・")} を受け取る。${[...src2].map(([v, h]) => `${v} は ${[...h].join("と")}${h.size < ks.length ? " だけ" : ""} から作る`).join("、")}`)
    }
  })
}

// 10 権限を確かめた対象が、その後の処理に渡っているか
if (on("10")) for (const [f, sf] of sfs) if (/route\.ts$/.test(f)) {
  const schemas = new Map()
  each(sf, (n) => { if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer && ts.isCallExpression(n.initializer) && /z\s*\.object$/.test(n.initializer.expression.getText(sf)) && ts.isObjectLiteralExpression(n.initializer.arguments[0] || n)) {
    const ks = []
    for (const q of n.initializer.arguments[0].properties) if (ts.isPropertyAssignment(q)) { const t = q.initializer.getText(sf).replace(/\s+/g, ""); const m = /^z\.object\(\{(id|sid|uid):/.exec(t); if (m) ks.push(`${q.name.getText(sf)}.${m[1]}`); else if (/(Id|Sid|Uid)$|^(id|sid|uid)$/.test(q.name.getText(sf))) ks.push(q.name.getText(sf)) }
    schemas.set(n.name.text, ks)
  } })
  each(sf, (n) => {
    if (!ts.isVariableDeclaration(n) || !ts.isIdentifier(n.name) || !n.initializer) return
    const m = /(\w+Schema)\.(?:safeParse|parse)\(/.exec(n.initializer.getText(sf))
    if (!m || !schemas.has(m[1]) || !hit(f, sf, n)) return
    const v = n.name.text
    let fn = n.parent
    while (fn && !ts.isFunctionLike(fn)) fn = fn.parent
    if (!fn) return
    let chk = null
    each(fn.body, (x) => { if (!chk && ts.isCallExpression(x) && /(validate|check|assert)\w*(Authority|Permission|Access)/.test(x.expression.getText(sf)) && new RegExp(`\\b${v}\\b`).test(x.getText(sf))) chk = x })
    if (!chk) { say("10 権限", f, sf, n, `${m[1]} を受け取るが、その値を使う権限の確認が無い`); return }
    const keys = schemas.get(m[1])
    let whole = false
    const used = new Set()
    each(fn.body, (x) => {
      if (x.getStart(sf) <= chk.getEnd()) return
      if (ts.isIdentifier(x) && x.text === v && x.parent && !(ts.isPropertyAccessExpression(x.parent) && x.parent.expression === x)) whole = true
      if (ts.isPropertyAccessExpression(x)) { const t = x.getText(sf).replace(/\?/g, ""); for (const k of keys) if (t === `${v}.${k}` || t === `${v}.${k.split(".")[0]}`) used.add(k) }
    })
    if (whole) return
    const miss = keys.filter((k) => !used.has(k))
    if (miss.length) say("10 権限", f, sf, chk, `${short(chk.expression.getText(sf), 40)} で確かめた値のうち、その後の処理に渡していないもの: ${miss.join(", ")}（渡しているもの: ${[...used].join(", ") || "なし"}）`)
  })
}

console.log(JSON.stringify(out))
