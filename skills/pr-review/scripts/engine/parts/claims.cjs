// 作者が書いた「約束」の候補を、1つずつ番号を付けて抜き出す（LLM なし）。使い方: node claims.cjs <説明文か、最初の資料> <差分> → JSON [{n, src, text}]
// 対象：PR の説明文の文と箇条書き、変更に含まれる文書（.md）の足した行、コードに足した注記（続いている行は1つにまとめる）、足したテストの件名は入れない
"use strict"
const fs = require("fs"), [desc0, diff] = process.argv.slice(2).map((f) => fs.readFileSync(f, "utf8")), i0 = desc0.indexOf("# 仕様の根拠"), i1 = desc0.search(/^# 差分/m), desc = i0 >= 0 && i1 > i0 ? desc0.slice(i0 + 7, i1) : desc0, out = [], seen = new Set()
const tok = (s) => { let a = 0, n = 0; for (const c of s) c.charCodeAt(0) < 128 ? a++ : n++; return a / 3.5 + n * 0.9 }
const put = (src, text) => { const t = text.replace(/\s+/g, " ").trim(), k = t.replace(/[`*\s]/g, ""); if (k.length < 12 || seen.has(k)) return; seen.add(k); out.push({ src, text: t.length > 260 ? t.slice(0, 260) + "…" : t }) }
// 文に分ける。箇条書きは、親の行を頭に付ける（「次のときは」だけでは意味が分からないため）
const lines = (src, body) => { let head = "", code = false, para = ""; const flush = () => { if (para) for (const s of para.split(/(?<=[。！？])(?!」|）|\))/)) put(src, s); para = "" }
  for (const l of body.split("\n")) { if (/^\s*```/.test(l)) { flush(); code = !code; continue } if (code) continue; if (/^\s*#/.test(l)) { flush(); head = l.replace(/^[\s#]+/, "").trim(); continue } if (/^\s*$/.test(l) || /^\s*(<!--|\|[\s:|-]+\|\s*$|---)/.test(l)) { flush(); continue } const m = /^(\s*)(?:[-*+]|\d+\.)\s+(.*)$/.exec(l); if (m) { flush(); put(src, (head ? `［${head}］` : "") + m[2]) } else if (/^\s*\|/.test(l)) { flush(); put(src, (head ? `［${head}］` : "") + l.trim()) } else para += (para ? " " : head ? `［${head}］` : "") + l.trim() } flush() }
lines("説明文", desc)
for (const s of diff.split(/^===== /m).slice(1)) {
  const [h, ...ls] = s.split("\n"), f = h.trim(); if (/(^|\/)(__tests__|testing|e2e|mocks?|stories)\/|\.(test|spec|stories)\./.test(f)) continue
  const add = ls.map((l) => /^ *(\d+) \+ (.*)$/.exec(l)).filter(Boolean).map((m) => [+m[1], m[2]])
  if (/\.md$/.test(f)) { lines(f, add.map((x) => x[1]).join("\n")); continue }
  let cur = null; const end = () => { if (cur && /[ぁ-んァ-ヶ一-龠]|[A-Za-z]{3,} [a-z]{2,} /.test(cur.t)) put(`${f}:${cur.a}${cur.b > cur.a ? "-" + cur.b : ""}`, cur.t); cur = null }
  let block = false
  for (const [n, x] of add) { const y = x.trim(); let c = null
    if (block) { c = y.replace(/\*\/.*$/, "").replace(/^\*+\s?/, ""); if (/\*\//.test(y)) block = false }
    else if (/^(\{\s*)?\/\*/.test(y)) { c = y.replace(/^(\{\s*)?\/\*+\s?/, "").replace(/\*\/.*$/, ""); if (!/\*\//.test(y)) block = true }
    else if (/^(\/\/|#(?!!)|--\s)/.test(y) && !/^\/\/\s*(eslint|@ts|biome)/.test(y)) c = y.replace(/^(\/\/+|#+|--)\s?/, "")
    else { const m = /\s\/\/\s(.+)$/.exec(x); if (m && !/https?:$/.test(x.slice(0, m.index + 1))) { end(); put(`${f}:${n}`, m[1]) } }
    if (c === null) { end(); continue } if (cur && n === cur.b + 1) { cur.b = n; cur.t += (/[ぁ-んァ-ヶ一-龠、。]$/.test(cur.t) ? "" : " ") + c } else { end(); cur = { a: n, b: n, t: c } } }
  end()
}
out.forEach((x, i) => (x.n = i + 1)); process.stdout.write(JSON.stringify(out)); if (process.env.STAT) console.error("約束の候補", out.length, "説明文", out.filter((x) => x.src === "説明文").length, "文書", out.filter((x) => /\.md/.test(x.src)).length, "注記", out.filter((x) => /:\d/.test(x.src)).length, "量", Math.round(tok(out.map((x) => x.src + x.text).join(""))))
