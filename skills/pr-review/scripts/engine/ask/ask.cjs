// コードから機械で出した事実と、LLM に必ず答えさせる問い（LLM なし）
// 使い方: DIRS=src,lambda,plugins node ask.cjs <コード> [差分] [--json]　差分があれば、差分に入っている所だけを出す
// 出す問いは3種類：状態（最初の状態で作った行）、見た入力（同じ型の入力を2つ以上受け取る関数）、宛先（認証の値を付けて送る通信）
"use strict"
const fs = require("fs"), { ts, load } = require("../ast-try/lib.cjs"), av = process.argv.slice(2).filter((x) => x !== "--json"), L = load(av[0]), C = L.prog.getTypeChecker(), K = ts.SyntaxKind
const D = {}; if (av[1]) for (const s of fs.readFileSync(av[1], "utf8").split(/^===== /m).slice(1)) { const f = s.split("\n")[0].trim(), v = (D[f] = new Set()); for (const m of s.matchAll(/^ *(\d+) \+ /gm)) v.add(+m[1]) }
const file = (n) => L.rel(n.getSourceFile().fileName), at = (n) => `${file(n)}:${L.line(n)}`, endl = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.end).line + 1
const inDiff = (n) => { if (!av[1]) return true; const v = D[file(n)]; if (!v) return false; for (let i = L.line(n), e = endl(n); i <= e; i++) if (v.has(i)) return true; return false }
const tx = (n, k = 64) => { const t = n.getText().replace(/\s+/g, " "); return t.length > k ? t.slice(0, k) + "…" : t }
const test = (f) => /(^|\/)(__tests__|testing|e2e|mocks?)\/|\.(test|spec|stories)\./.test(f), SRC = L.srcs.filter((s) => !test(L.rel(s.fileName)))
const list = (a, k = 6) => a.slice(0, k).join("、") + (a.length > k ? `、ほか${a.length - k}か所` : ""), uniq = (a) => [...new Set(a)]
const Q = []

// ---- 1. 状態：決まった値で作った行を、次の値へ進める書き込み ----
{ const camel = (s) => s.replace(/_(\w)/g, (_, c) => c.toUpperCase()), W = [], cols = new Map()
  const tableOf = (e) => { for (let x = e; x; x = ts.isCallExpression(x) || ts.isPropertyAccessExpression(x) || ts.isAwaitExpression(x) ? x.expression : null) if (ts.isCallExpression(x) && ts.isPropertyAccessExpression(x.expression) && /^(insert|update|insertInto|updateTable)$/.test(x.expression.name.text) && x.arguments[0]) { const a = x.arguments[0], op = /^insert/.test(x.expression.name.text) ? "作る" : "直す"; if (ts.isStringLiteralLike(a)) return [op, camel(a.text)]; if (ts.isPropertyAccessExpression(a)) return [op, a.name.text]; if (ts.isIdentifier(a)) return [op, a.text] } return null }
  for (const s of SRC) L.walk(s, (n) => { if (!ts.isCallExpression(n) || !ts.isPropertyAccessExpression(n.expression) || !/^(values|set)$/.test(n.expression.name.text)) return
    const t = tableOf(n.expression.expression), o = n.arguments[0]; if (!t || !o) return
    L.walk(o, (p) => { if ((!ts.isPropertyAssignment(p) && !ts.isShorthandPropertyAssignment(p)) || !ts.isObjectLiteralExpression(p.parent)) return; const v = ts.isPropertyAssignment(p) ? p.initializer : p.name; W.push({ op: t[0], k: t[1] + "." + p.name.getText().replace(/["']/g, ""), lit: ts.isStringLiteralLike(v) ? v.text : null, v: tx(v, 60), n: p, top: L.top(p) }) }) })
  for (const w of W) { if (!cols.has(w.k)) cols.set(w.k, []); cols.get(w.k).push(w) }
  const users = (t) => { const o = []; for (const s of SRC) L.walk(s, (m) => { if (ts.isIdentifier(m) && ts.isCallExpression(m.parent) && m.parent.expression === m && L.resolve(m).includes(t) && L.top(m) !== t) o.push(m.parent) }); return o }
  const writes = (n, k) => { let h = false; L.walk(n, (m) => { if (ts.isIdentifier(m)) for (const t of L.resolve(m)) if (cols.get(k).some((w) => w.op === "直す" && w.top === t)) h = true }); return h || cols.get(k).some((w) => w.op === "直す" && w.n.getSourceFile() === n.getSourceFile() && w.n.pos >= n.pos && w.n.end <= n.end) }
  for (const [k, ws] of cols) { const mk = ws.filter((w) => w.op === "作る" && w.lit), up = ws.filter((w) => w.op === "直す"); if (!mk.length || !up.length || ![...mk, ...up].some((w) => inDiff(w.top))) continue
    const bad = [], half = []
    for (const w of mk) for (const c of users(w.top)) { const fn = L.top(c); L.walk(fn, (a) => { if (!ts.isAwaitExpression(a) || a.pos <= c.end) return
      const x = a.expression, caught = ts.isCallExpression(x) && ts.isPropertyAccessExpression(x.expression) && x.expression.name.text === "catch" ? x.arguments[0] : null; let tr = null
      for (let p = a.parent; p && p !== fn.parent; p = p.parent) if (ts.isTryStatement(p) && a.pos >= p.tryBlock.pos && a.end <= p.tryBlock.end && p.catchClause) { tr = p.catchClause; break }
      const h = caught || tr; if (h && writes(h, k)) return; (h ? half : bad).push(`\`${(x.getText().match(/^[\w.]+/) || ["(式)"])[0]}\`（${at(a)}）`) }) }
    Q.push({ kind: "状態", w: 1, title: `\`${k}\` は「${uniq(mk.map((w) => w.lit)).join("」「")}」で作られる`, fact: [`作る所は ${list(uniq(mk.map((w) => `\`${L.nameOf(w.top)}\`（${at(w.n)}）`)))}。`, `次の値へ進める書き込みは ${up.length}か所：${list(up.map((w) => { const u = users(w.top); return `\`${L.nameOf(w.top)}\`（${at(w.n)}、値は \`${w.v}\`${u.length ? `、呼び出し元 ${list(u.map(at), 3)}` : ""}）` }))}。`, bad.length ? `行を作った後の ${list(uniq(bad))} が失敗しても、この値は書かれない。` : "", half.length ? `${list(uniq(half))} の失敗は受け止めるが、この値は書かれない。` : ""].filter(Boolean).join(""), ask: "次の値へ進める書き込みに、着かないまま終わる道と、着くのが遅れる道を、全部挙げる。それぞれの間、この値を読む側（画面・ほかの処理・利用者）には何と見え、いつ終わるか。" }) } }

// ---- 2. 見た入力：同じ型の入力を2つ以上受け取る関数が、結果ごとに見た入力 ----
{ const plain = (t) => /^(string|number|boolean|unknown|any|Date|null|undefined|\s|\||\[\]|Array<|ReadonlyArray<|>|"[^"]*")+$/.test(t) || /=>/.test(t) || t.length < 3
  const real = (s) => (s && s.flags & ts.SymbolFlags.Alias ? C.getAliasedSymbol(s) : s)
  const members = (type) => { if (!type) return []; let m = ts.isTypeLiteralNode(type) ? type.members : null
    if (ts.isTypeReferenceNode(type) && ts.isIdentifier(type.typeName)) for (const d of real(C.getSymbolAtLocation(type.typeName))?.declarations || []) { if (ts.isInterfaceDeclaration(d)) m = d.members; else if (ts.isTypeAliasDeclaration(d) && ts.isTypeLiteralNode(d.type)) m = d.type.members }
    return m ? m.filter((p) => ts.isPropertySignature(p) && p.type).map((p) => [p.name.getText(), p.type.getText().replace(/\s+/g, " ").replace(/^(Readonly|Partial)<(.*)>$/, "$2")]) : [] }
  const leaves = (s) => !!s && (ts.isReturnStatement(s) || ts.isThrowStatement(s) || ts.isContinueStatement(s) || ts.isBreakStatement(s) || (ts.isBlock(s) && s.statements.length > 0 && leaves(s.statements.at(-1))) || (ts.isIfStatement(s) && !!s.elseStatement && leaves(s.thenStatement) && leaves(s.elseStatement)))
  const body = (s) => (ts.isBlock(s) ? s.statements : [s])
  const look = (fn, name) => { if (!fn.body || !ts.isBlock(fn.body) || !inDiff(fn)) return
    const src = new Map()
    for (const p of fn.parameters) { if (ts.isIdentifier(p.name)) { const m = members(p.type); for (const [k, t] of m) src.set(`${p.name.text}.${k}`, t); if (p.type && !m.length) src.set(p.name.text, p.type.getText().replace(/\s+/g, " ")) } else if (ts.isObjectBindingPattern(p.name)) { const m = new Map(members(p.type)); for (const e of p.name.elements) { const k = (e.propertyName ?? e.name).getText(); if (m.has(k) && ts.isIdentifier(e.name)) src.set(e.name.text, m.get(k)) } } }
    const by = new Map(); for (const [k, t] of src) if (!plain(t)) by.set(t, [...(by.get(t) ?? []), k])
    for (const G of [...by.values()].filter((g) => g.length >= 2 && g.length <= 4)) {
      const T = new Map(), get = (n) => { const o = new Set(); (function g(x) { if (ts.isPropertyAccessExpression(x)) { const k = x.getText(); if (G.includes(k)) { o.add(k); return } return g(x.expression) } if (ts.isPropertyAssignment(x)) return g(x.initializer); if (ts.isIdentifier(x)) { if (G.includes(x.text)) o.add(x.text); for (const v of T.get(x.text) ?? []) o.add(v); return } ts.forEachChild(x, g) })(n); return o }
      const put = (v, S) => { const h = T.get(v) ?? T.set(v, new Set()).get(v); let c = false; for (const x of S) if (!h.has(x)) { h.add(x); c = true } return c }
      const names = (b) => (ts.isIdentifier(b) ? [b.text] : b.elements ? b.elements.flatMap((e) => (e.name ? names(e.name) : [])) : [])
      for (let i = 0, c = true; c && i < 8; i++) { c = false; L.walk(fn.body, (n) => {
        if (ts.isVariableDeclaration(n) && n.initializer) for (const v of names(n.name)) c = put(v, get(n.initializer)) || c
        if (ts.isForOfStatement(n) && ts.isVariableDeclarationList(n.initializer)) for (const v of names(n.initializer.declarations[0].name)) c = put(v, get(n.expression)) || c
        if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) && /^(set|add|push|unshift)$/.test(n.expression.name.text) && ts.isIdentifier(n.expression.expression)) for (const a of n.arguments) c = put(n.expression.expression.text, get(a)) || c
        if (ts.isBinaryExpression(n) && n.operatorToken.kind === K.EqualsToken && ts.isIdentifier(n.left)) c = put(n.left.text, get(n.right)) || c }) }
      const rows = [], run = (stmts, seen, deep) => { let S = new Set(seen), did = null; const flush = () => { if (did) rows.push([did, new Set(S)]); did = null }
        for (const s of stmts) {
          if (ts.isIfStatement(s)) { const S2 = new Set([...S, ...get(s.expression)]); run(body(s.thenStatement), S2, true); if (s.elseStatement) run(body(s.elseStatement), S2, true); if (leaves(s.thenStatement)) { S = S2; deep = true } }
          else if (ts.isForOfStatement(s) || ts.isForStatement(s) || ts.isWhileStatement(s)) run(body(s.statement), S, deep)
          else if (ts.isTryStatement(s)) run(s.tryBlock.statements, S, deep)
          else if (ts.isReturnStatement(s)) { if (!did && s.expression && deep) did = s; flush() }
          else if (ts.isThrowStatement(s)) { did = s; flush() }
          else if (ts.isExpressionStatement(s) && deep && !did) { const x = s.expression; if ((ts.isCallExpression(x) && ts.isPropertyAccessExpression(x.expression) && /^(push|add|set)$/.test(x.expression.name.text)) || (ts.isBinaryExpression(x) && x.operatorToken.kind >= K.FirstAssignment && x.operatorToken.kind <= K.LastAssignment)) did = s } }
        flush() }
      run(fn.body.statements, new Set(), false)
      const used = rows.filter((r) => r[1].size), some = used.filter((r) => r[1].size < G.length), all = used.filter((r) => r[1].size === G.length); if (!some.length || !all.length) continue
      const grp = new Map(); for (const [n, S] of some) { const k = [...S].map((x) => `\`${x}\``).join("・"); grp.set(k, [...(grp.get(k) ?? []), `${L.line(n)}行 \`${tx(n, 56)}\``]) }
      Q.push({ kind: "見た入力", w: 1, title: `\`${name}\`（${at(fn)}）は、同じ型の入力 ${G.map((g) => `\`${g}\``).join("・")} を受け取る`, fact: [...grp].map(([k, v]) => `次の結果は ${k} だけを見て決めていて、${G.filter((g) => !k.includes(`\`${g}\``)).map((g) => `\`${g}\``).join("・")} を見ていない：${list(v, 8)}。`).join("") + `全部を見てから決めるのは ${list(all.map(([n]) => `${L.line(n)}行`), 8)}。`, ask: "入力どうしの中身が食い違うとき（片方にしかない、キーが違う、片方だけ古い）、上に並べた結果ごとに何が起きるか。利用者に知らされるか。" }) } }
  for (const s of SRC) L.walk(s, (n) => { if (ts.isFunctionDeclaration(n) || ts.isArrowFunction(n) || ts.isFunctionExpression(n) || ts.isMethodDeclaration(n)) look(n, n.name?.getText() ?? (ts.isVariableDeclaration(n.parent) ? n.parent.name.getText() : "（名前なし）")) }) }

// ---- 3. 宛先：認証の値を付けて送る通信の、宛先の出どころ ----
{ const SECRET = /^["'`]?(authorization|x-api-key|cookie|x-[a-z-]*(key|token|secret))["'`]?$/i, real = (s) => (s && s.flags & ts.SymbolFlags.Alias ? C.getAliasedSymbol(s) : s)
  const puts = new Map(), calls = new Map(); for (const s of SRC) L.walk(s, (n) => { if (ts.isPropertyAssignment(n) || ts.isShorthandPropertyAssignment(n)) { const k = n.name.getText(); puts.set(k, [...(puts.get(k) ?? []), n]) } if (ts.isCallExpression(n) && ts.isIdentifier(n.expression)) calls.set(n.expression.text, [...(calls.get(n.expression.text) ?? []), n]) })
  const strip = (n) => { while (n && (ts.isAsExpression(n) || ts.isNonNullExpression(n) || ts.isParenthesizedExpression(n) || ts.isAwaitExpression(n) || (ts.isBinaryExpression(n) && /^(\?\?|\|\|)$/.test(n.operatorToken.getText())))) n = n.expression ?? n.left; return n }
  const near = (n, f) => { const d = (a, b) => { a = a.split("/"); b = b.split("/"); let i = 0; while (a[i] === b[i] && i < a.length) i++; return i }; const m = Math.max(...n.map((x) => d(x.getSourceFile().fileName, f))); return n.filter((x) => d(x.getSourceFile().fileName, f) === m) }
  const trace = (n, path = [], seen = new Set()) => { n = strip(n); if (!n || seen.has(n) || path.length > 8) return path; seen.add(n); const me = `\`${tx(n)}\`（${at(n)}）`, f = n.getSourceFile().fileName
    if (ts.isTemplateExpression(n)) return n.head.text ? [...path, me] : trace(n.templateSpans[0].expression, path, seen)
    if (ts.isStringLiteralLike(n) || /^process\.env\b/.test(n.getText())) return [...path, me]
    if (ts.isNewExpression(n) && /URL$/.test(n.expression.getText())) return trace((n.arguments ?? []).at(-1), path, seen)
    if (ts.isCallExpression(n)) return [...path, me]
    if (ts.isPropertyAccessExpression(n)) { const p = near(puts.get(n.name.text) ?? [n], f).filter((x) => x !== n && !(ts.isPropertyAssignment(x) && x.initializer.getText() === n.getText()))[0]; return p ? trace(ts.isPropertyAssignment(p) ? p.initializer : p.name, [...path, me], seen) : [...path, me] }
    if (ts.isIdentifier(n)) { const d = real(ts.isShorthandPropertyAssignment(n.parent) ? C.getShorthandAssignmentValueSymbol(n.parent) : C.getSymbolAtLocation(n))?.declarations?.[0]
      if (d && ts.isVariableDeclaration(d) && d.initializer) return trace(d.initializer, path, seen)
      if (d && ts.isBindingElement(d)) { const k = (d.propertyName ?? d.name).getText(), p = near(puts.get(k) ?? [n], f).filter((x) => x !== n)[0]; return p ? trace(ts.isPropertyAssignment(p) ? p.initializer : p.name, [...path, me], seen) : [...path, me] }
      if (d && ts.isParameter(d)) { const fn = d.parent, nm = fn.name?.getText() ?? (ts.isVariableDeclaration(fn.parent) ? fn.parent.name.getText() : null), i = fn.parameters.indexOf(d), c = (calls.get(nm) ?? []).filter((x) => x.arguments[i])[0]; return c ? trace(c.arguments[i], [...path, me], seen) : [...path, `引数 ${me}`] } }
    return [...path, me] }
  const by = new Map()
  for (const s of SRC) L.walk(s, (n) => { if (!ts.isCallExpression(n) || n.arguments.length < 2) return
    const o = n.arguments.find((a) => ts.isObjectLiteralExpression(a) && a.properties.some((p) => ts.isPropertyAssignment(p) && p.name.getText() === "headers")); if (!o) return
    let k = null; L.walk(o.properties.find((p) => ts.isPropertyAssignment(p) && p.name.getText() === "headers").initializer, (x) => { if (ts.isPropertyAssignment(x) && SECRET.test(x.name.getText())) k ??= x }); if (!k || !(inDiff(n) || inDiff(L.top(n) ?? n))) return
    const t = trace(n.arguments[0]), g = t.at(-1); by.set(g, [...(by.get(g) ?? []), { n, k, t }]) })
  for (const g of by.values()) { if (/^`["'`]/.test(g[0].t.at(-1) ?? "")) continue // 宛先が固定の文字なら、変えられない
    Q.push({ kind: "宛先", w: 1, title: `認証の値 \`${tx(g[0].k, 50)}\` を付けて送る通信の、宛先の出どころ`, fact: `通信は ${list(g.map((x) => at(x.n)))}。宛先は ${g[0].t.join(" ← ")}。`, ask: "宛先の元の値を書けるのは誰か（運用する側だけか、利用する側も書けるか）。別の宛先に変えられたとき、誰の認証の値が、どこへ渡るか。" }) } }

if (process.argv.includes("--json")) console.log(JSON.stringify(Q)); else console.log(Q.map((q, i) => `### 問い${i + 1}（${q.kind}）：${q.title}\n- 事実：${q.fact}\n- 問い：${q.ask}`).join("\n\n") || "（問いはない）")
