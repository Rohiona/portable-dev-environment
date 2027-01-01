// 担当の LLM から、指摘と、疑いごとの結果を受け取る道具「submit」（MCP、標準入出力。依存なし）。1件ずつ確かめ、受け取ったものはその場で out.jsonl に書き足す。書き直し・削除はしない
// 環境変数: DIR＝記録を置く所、WHO＝担当の記号（例 A）、ROOT＝題材のフォルダ（repo/ と before/ がある）、PLANS＝道具 look の記録（疑いの一覧を読む。無ければ空）、QS＝この担当が答える「機械からの問い」の数
"use strict"
const fs = require("fs"),
  path = require("path"),
  crypto = require("crypto"),
  E = process.env,
  DIR = E.DIR,
  WHO = E.WHO || "X",
  LOG = DIR && path.join(DIR, "out.jsonl")
const KIND = ["指摘", "抜け"],
  WEIGHT = ["大", "中", "小"],
  YN = ["はい", "いいえ", "不明"],
  SIZE = ["コードは変えない", "数行", "数十行", "それ以上", "分からない"],
  TSIZE = ["足さなくてよい", ...SIZE.slice(1)],
  RANGE = "数行＝1〜9行、数十行＝10〜99行、それ以上＝100行以上（足した行と消した行の合計）",
  SCOPE = ["含まれる", "含まれない", "分からない"],
  SHORT = [
    ["title", "題", 70],
    ["brief", "実害", 60],
    ["when", "発生条件", 60],
    ["fix", "修正案", 60],
    ["decide", "先に決めること", 60],
    ["risk", "一緒に確かめること", 60],
    ["unsure", "確かめられなかったこと", 60],
  ],
  RES = ["反例あり", "反例なし", "未確認"],
  HARM = [
    "データが消える・おかしくなる",
    "使えない・止まる",
    "失敗が伝わらない",
    "表示・URL がおかしい",
    "権限・情報漏れ",
    "遅い・費用がかかる",
    "運用の手間・誤った判断",
    "分からない",
  ]
const STRICT = E.PR_REVIEW_STRICT === "1"
const KEYS = (E.KEYS || "").split(",").filter(Boolean) // 渡す key が決まっているとき（説明だけの試験）
const S = (d, x) => ({ type: "string", description: d, ...x }),
  L = (d) => ({ type: "array", items: { type: "string" }, description: d })
const F = {
  key: KEYS.length
    ? S("一覧の記号。この中から選ぶ。同じ記号を、別の件に使わない", { enum: KEYS })
    : S("自分で付ける番号。1、2、3…。ほかの話に同じ番号を使わない"),
  kind: S("指摘＝根拠のある具体的な実害（条件付きも含む）／抜け＝仕様自体が未決", { enum: KIND }),
  title: S(
    "指摘は「誰が何をすると、何が起きるか」、抜けは「どの場面で、何が決まっていないか」。1文。関数名や変数名を使わない",
  ),
  brief: S("実害。誰が何に困るか。データが消えるか、元に戻せるか。60字まで"),
  when: S("発生条件。ふつうの操作だけで起きるか、何が重なると起きるか。60字まで"),
  scope: S("説明文に書かれた、この変更の目的に含まれる話か", { enum: SCOPE }),
  fix: S("修正案の候補。60字まで。思い付かなければ「なし」"),
  touch: L(
    "修正案で変える所。`ファイル:行`。PR の説明文なら `desc.md:行`（行が分からなければ「説明文」）。修正案が「なし」なら空",
  ),
  size: S(
    "修正案の、実装だけの量。いちばんありそうなもの。" +
      RANGE +
      "。PR の説明文や文書だけを直すなら「コードは変えない」。判断の材料が足りなければ「分からない」",
    { enum: SIZE },
  ),
  tests: S("修正案のために足す・直すテストの量。いちばんありそうなもの。" + RANGE, { enum: TSIZE }),
  decide: S("人が決める仕様。60字まで。抜けでは必ず書く。指摘で人が決めることがなければ「なし」"),
  risk: S(
    "修正するときに、一緒に確かめること。影響するかもしれない動き。60字まで。無ければ「見つからない」",
  ),
  weight: S("指摘のときだけ", { enum: WEIGHT }),
  harm: S("困ることの種類。いちばん近いもの1つ", { enum: HARM }),
  place: S(
    "この話のいちばん中心になる、差分にあるファイルのパス。1つに決められなければ「分からない」",
  ),
  premise: S("前提"),
  happens: S("起きること（指摘のとき）"),
  undecided: S("決まっていないこと（抜けのとき）"),
  now: S("今の動き（抜けのとき）"),
  trouble: S("困ること"),
  recover: S("戻し方（指摘のとき）"),
  before_answer: S("変更前にも起きたか", { enum: YN }),
  before_why: S("変更前はどうだったか。1〜2文"),
  before_refs: L("変更前の根拠。`ファイル:行`"),
  purpose: S("変更の目的との関係（指摘のとき）"),
  refs: L("根拠。変更後のコードの `ファイル:行`"),
  unsure: S("未確認の事実と確かめ方。60字まで。なければ「なし」"),
  replace: {
    type: "boolean",
    description: "前に受け取られた同じ key の指摘を、書き直すときだけ true",
  },
}
const TOOL = {
  name: "submit",
  description:
    "見つけた指摘・仕様の抜けと、疑いごとの結果を渡す。何件でも、1回にまとめて渡す。機械が1件ずつ確かめて保存し、書き直すものと、結果がまだ無いものを返す。",
  inputSchema: {
    type: "object",
    properties: {
      about: {
        type: "object",
        description: "この変更の前提。頼まれた担当だけが、1回渡す",
        properties: {
          change: S("今回の変更。何のために、何がどう変わるか。80字まで"),
          know: L("指摘を読むために知っておく決まり。3つまで、1つ60字まで"),
        },
        required: ["change", "know"],
      },
      findings: {
        type: "array",
        description: "指摘と、仕様の抜け",
        items: {
          type: "object",
          properties: F,
          required: [
            "key",
            "kind",
            "title",
            "brief",
            "when",
            "scope",
            "fix",
            "touch",
            "size",
            "tests",
            "decide",
            "risk",
            "unsure",
            "harm",
            "place",
            "premise",
            "trouble",
            "before_answer",
            "before_why",
            "before_refs",
            "refs",
          ],
        },
      },
      checks: {
        type: "array",
        description: "疑いごと・機械からの問いごとの結果",
        items: {
          type: "object",
          properties: {
            id: S(`疑いの番号（例 A3）か、機械からの問いの番号（例 問い1）`),
            result: S("反例あり＝困ることが起きる／反例なし＝起きない／未確認＝決められない", {
              enum: RES,
            }),
            findings: L("反例ありのとき、それを書いた findings の key"),
            note: S(
              "反例なし＝起きない理由と決め手の `ファイル:行`。未確認＝何が分かれば決まるか。1行",
            ),
          },
          required: ["id", "result"],
        },
      },
    },
  },
  _meta: { "anthropic/alwaysLoad": true },
}
const sha = (o) => crypto.createHash("sha1").update(JSON.stringify(o)).digest("hex").slice(0, 12),
  str = (v) => (typeof v === "string" ? v.trim() : typeof v === "number" ? String(v) : ""),
  list = (v) =>
    (Array.isArray(v) ? v : typeof v === "string" ? v.split(/[、,\n]/) : []).map(str).filter(Boolean)
// 場所が本当にあるか。書かれたパスが途中からでも、1つに決まれば認める
const FILES = {}
const walk = (d, r = "") => {
  let o = []
  try {
    for (const e of fs.readdirSync(path.join(d, r), { withFileTypes: true })) {
      if (e.name === "node_modules" || e.name === ".git") continue
      const p = r ? r + "/" + e.name : e.name
      if (e.isDirectory()) o = o.concat(walk(d, p))
      else o.push(p)
    }
  } catch {}
  return o
}
const N = {},
  lines = (p) => (N[p] ??= fs.readFileSync(p, "utf8").split("\n").length)
const DESC = /^`?(?:PR ?の)?説明文`?$|^`?(?:\.\/)?desc\.md(?::(\d+)(?:\s*[-–〜~]\s*(\d+))?)?`?$/,
  isDesc = (r) => DESC.test(r.trim())
const place = (ref, sides) => {
  const d = DESC.exec(ref.trim())
  if (d) {
    const f = path.join(E.ROOT || ".", "desc.md")
    return !d[1]
      ? null
      : !fs.existsSync(f)
        ? "無いファイル"
        : +d[1] > 0 && +(d[2] || d[1]) <= lines(f)
          ? null
          : "無い行"
  }
  const m = /^`?(?:\.\/)?(repo\/|before\/)?([^`:]+?)(?::(\d+)(?:\s*[-–〜~]\s*(\d+))?.*)?`?$/.exec(ref)
  if (!m || !m[3]) return "行が書かれていない"
  let near = "無いファイル"
  for (const s of m[1] ? [m[1].slice(0, -1)] : sides) {
    const d = path.join(E.ROOT || ".", s),
      all = (FILES[s] ??= walk(d)),
      c = all.includes(m[2]) ? [m[2]] : all.filter((f) => f.endsWith("/" + m[2]))
    if (!c.length) continue
    if (c.some((f) => +(m[4] || m[3]) <= lines(path.join(d, f)) && +m[3] > 0)) return null
    near = "無い行"
  }
  return near
}
const refs = (a, sides, what) => {
  const o = []
  for (const r of a)
    for (const x of r.match(/[^\s`、,（）()「」]+:\d+(?:\s*[-–〜~]\s*\d+)?/g) || [r]) {
      const b = place(x, sides)
      if (b) o.push(`${what}「${x.slice(0, 80)}」は${b}`)
    }
  return o
}
const flaws = (b) => {
  const o = [],
    need = (k, n) => {
      if (!b[k] || (Array.isArray(b[k]) && !b[k].length)) o.push(n + "が無い")
    },
    one = (k, v, n) => {
      if (!v.includes(b[k])) o.push(`${n}は「${v.join("・")}」のどれか`)
    }
  one("kind", KIND, "kind")
  for (const [k, n] of [
    ...SHORT,
    ["premise", "前提"],
    ["trouble", "困ること"],
    ["refs", "根拠"],
    ["before_why", "変更前の説明"],
    ...(b.kind === "抜け"
      ? [
          ["undecided", "決まっていないこと"],
          ["now", "今の動き"],
        ]
      : [
          ["happens", "起きること"],
          ["recover", "戻し方"],
          ["purpose", "目的との関係"],
        ]),
  ])
    need(k, n)
  one("size", SIZE, "実装の量")
  one("tests", TSIZE, "テストの量")
  one("scope", SCOPE, "変更の目的に含まれるか")
  if (b.fix && !/^なし/.test(b.fix)) {
    need("touch", "修正案で変える所")
    const f = b.touch.map((x) => x.replace(/`/g, "").replace(/:\d.*$/, "")),
      doc = (x, i) => isDesc(b.touch[i]) || /\.md$/.test(x)
    if (f.length && f.every(doc) && b.size !== "コードは変えない")
      o.push("変える所が説明文や文書だけなら、実装の量は「コードは変えない」にする")
    if (b.size === "コードは変えない" && f.some((x) => /\.([cm]?[jt]sx?|tf|py)$/.test(x)))
      o.push("変える所にコードがあるのに、実装の量が「コードは変えない」になっている")
    if (b.size === "分からない" && /^なし/.test(b.unsure))
      o.push(
        "実装の量が「分からない」なら、何によって量が変わるかを、確かめられなかったこと（unsure）に書く",
      )
  }
  o.push(...refs(b.touch, ["repo"], "変える所"))
  for (const [k, n, m] of SHORT)
    if ([...b[k]].length > m * 1.1) o.push(`${n}が${[...b[k]].length}字ある。${m}字までに縮める`)
  if (b.kind !== "抜け") one("weight", WEIGHT, "重さ")
  one("before_answer", YN, "変更前にも起きたか")
  if (b.before_answer !== "不明") need("before_refs", "変更前の根拠")
  return o.concat(
    refs(b.refs, ["repo"], "根拠"),
    refs(b.before_refs, ["before", "repo"], "変更前の根拠"),
  )
}
// ここまでの記録を読み直して、続きから始める。途中で切れた行は飛ばす
const st = { got: [], latest: new Map(), key: new Map(), back: new Map(), chk: new Map(), n: 0, torn: 0 }
const apply = (e) => {
  if (e.t === "about") st.about = 2
  if (e.t === "about-rejected") st.about = Math.max(st.about || 0, 1)
  if (e.t === "finding") {
    st.latest.set(e.id, e)
    if (!st.got.includes(e.id)) st.got.push(e.id)
  }
  if (e.t === "finding" || e.t === "alias") {
    const k = st.key.get(e.key) || []
    if (!k.includes(e.id)) st.key.set(e.key, [...k, e.id])
    st.back.delete(e.key)
  }
  if (e.t === "rejected") st.back.set(e.key, (st.back.get(e.key) || 0) + 1)
  if (e.t === "check") st.chk.set(e.id, e)
  if (e.t === "check-rejected") st.back.set("c:" + e.id, 1)
  if (e.t === "call") st.n = e.n
}
if (LOG && fs.existsSync(LOG))
  for (const l of fs.readFileSync(LOG, "utf8").split("\n"))
    if (l.trim())
      try {
        apply(JSON.parse(l))
      } catch {
        st.torn++
      }
const add = (e) => {
  let h = ""
  try {
    const s = fs.statSync(LOG).size
    if (s) {
      const f = fs.openSync(LOG, "r"),
        b = Buffer.alloc(1)
      fs.readSync(f, b, 0, 1, s - 1)
      fs.closeSync(f)
      if (b[0] !== 10) h = "\n"
    }
  } catch {}
  const f = fs.openSync(LOG, "a", 0o600)
  fs.writeSync(f, h + JSON.stringify(e) + "\n")
  fs.fsyncSync(f)
  fs.closeSync(f)
  apply(e)
}
const wanted = () => {
  const o = new Set()
  for (let i = 1; i <= +(E.QS || 0); i++) o.add("問い" + i)
  try {
    for (const f of fs.readdirSync(E.PLANS || ""))
      if (/^plan-[1-9]\d*\.md$/.test(f))
        for (const m of fs
          .readFileSync(path.join(E.PLANS, f), "utf8")
          .matchAll(/^#+\s*疑い\s*([A-Z]?)\s*(\d+)/gm))
          o.add((m[1] || WHO) + m[2])
  } catch {}
  return [...o]
}
const list2 = (v) => (Array.isArray(v) ? v : str(v).split("\n")).map(str).filter(Boolean) // 文の一覧。読点では分けない
const arr = (v) => {
  if (typeof v === "string") {
    try {
      v = JSON.parse(v)
    } catch {
      return v.trim() ? [v] : []
    }
  }
  return v === undefined || v === null ? [] : Array.isArray(v) ? v : [v]
}
const submit = (a) => {
  const t0 = Date.now(),
    ok = [],
    same = [],
    ng = [],
    c = { ok: 0, ng: [] },
    fs1 = arr(a?.findings),
    cs = arr(a?.checks),
    t = new Date().toISOString()
  for (const f of fs1) {
    if (!f || typeof f !== "object" || Array.isArray(f)) {
      add({
        t: "rejected",
        key: "?" + sha(f),
        time: t,
        why: ["項目に分かれていない"],
        body: { title: String(f).slice(0, 4000) },
      })
      ng.push("項目に分かれていないものが1件：決めた項目に分けて渡す")
      continue
    }
    if (KEYS.length && !KEYS.includes(str(f.key))) {
      add({ t: "outside", key: str(f.key), time: t, title: str(f.title) })
      ng.push(`${str(f.key) || "key なし"}（一覧に無い key。渡すのは ${KEYS.join("・")} だけ）`)
      continue
    }
    const b = {}
    for (const k of Object.keys(F))
      if (k !== "key" && k !== "replace") b[k] = /refs$|^touch$/.test(k) ? list(f[k]) : str(f[k])
    if (!HARM.includes(b.harm)) b.harm = "分からない"
    if (!b.place) b.place = "分からない"
    const extra = Object.keys(f).filter((k) => !(k in F))
    if (extra.length) b.extra = Object.fromEntries(extra.map((k) => [k, f[k]])) // 決めていない項目に書かれたことも、捨てない
    const s = sha(b),
      key = str(f.key) || "無" + s.slice(0, 4)
    // Separate readers may use different keys for the exact same finding.
    // Retain all check keys and store the canonical body once.
    const old = st.key.get(key)
    const duplicate = [...st.latest.values()].find(e =>
      e.sha === s && JSON.stringify(e.body) === JSON.stringify(b) && (!old || old.includes(e.id))
    )
    if (duplicate) {
      // An explicit retry of the original body also resolves a rejected correction.
      const retry = STRICT && st.back.has(key)
      if (!old || (retry && key !== duplicate.key))
        add({ t: "alias", key, id: duplicate.id, sha: s, time: t })
      else if (retry) add({ ...duplicate, time: t })
      same.push(key + "→" + duplicate.id)
      continue
    }
    const w = flaws(b)
    if (STRICT && old && f.replace !== true)
      w.push("受理済みの key です。訂正には replace=true、別件には別の key を使ってください。")
    if (w.length && (STRICT || !st.back.has(key))) {
      add({ t: "rejected", key, time: t, why: w, body: b, strict: STRICT })
      ng.push(`${key}（${w.join("。")}）`)
      continue
    } // 突き返すのは1回だけ。2回目は、不備の印を付けて受け取る
    const id = f.replace === true && old ? old[old.length - 1] : `${WHO}-${st.got.length + 1}`
    add({ t: "finding", id, key, sha: s, time: t, ...(w.length ? { flaws: w } : {}), body: b })
    ok.push(`${key}→${id}`)
  }
  let ab = ""
  if (a?.about && typeof a.about === "object") {
    const len = (x) => [...x].length,
      v = { change: str(a.about.change), know: list2(a.about.know) },
      w = []
    if (!v.change) w.push("今回の変更が無い")
    if (len(v.change) > 88) w.push(`今回の変更が${len(v.change)}字ある。80字までに縮める`)
    if (v.know.length > 3) w.push(`知っておくことが${v.know.length}個ある。3つまでに絞る`)
    v.know.forEach((x, i) => {
      if (len(x) > 66) w.push(`知っておくことの${i + 1}つ目が${len(x)}字ある。60字までに縮める`)
    })
    if (w.length && (STRICT || !st.about)) {
      add({ t: "about-rejected", time: t, why: w, ...v })
      ab = "書き直す前提（about）：" + w.join("。")
    } else {
      add({ t: "about", time: t, ...v, ...(w.length ? { flaws: w } : {}) })
      ab = "受け取った前提：1件"
    }
  }
  const W = wanted(),
    known = (k) => st.key.has(k) || st.back.has(k)
  for (const x of cs) {
    let id = str(x?.id).replace(/\s/g, ""),
      m
    if ((m = /^疑い([A-Z]?\d+)$/.exec(id))) id = m[1]
    if (/^\d+$/.test(id)) id = WHO + id
    const r = str(x?.result),
      k = list(x?.findings),
      note = str(x?.note),
      w = []
    if (!id) w.push("番号が無い")
    if (!RES.includes(r)) w.push(`結果は「${RES.join("・")}」のどれか`)
    if (r === "反例あり" && !k.some(known))
      w.push("どの指摘か（findings に key）が無い。まだ書いていなければ、指摘も一緒に渡す")
    if ((r === "反例なし" || r === "未確認") && !note)
      w.push(r === "未確認" ? "何が分かれば決まるかが無い" : "理由が無い")
    const e = { id: id || "?", result: r, findings: k, note },
      p = st.chk.get(e.id)
    if (p && sha([p.result, p.findings, p.note]) === sha([r, k, note])) {
      c.ok++
      continue
    }
    if (w.length && (STRICT || !st.back.has("c:" + e.id))) {
      add({ t: "check-rejected", ...e, time: t, why: w })
      c.ng.push(`${e.id}（${w.join("。")}）`)
      continue
    }
    add({ t: "check", ...e, time: t, ...(w.length ? { flaws: w } : {}) })
    c.ok++
  }
  const left = W.filter((i) => !st.chk.has(i))
      .concat(E.ABOUT === "1" && st.about !== 2 ? ["about（この変更の前提）"] : [])
      .concat(KEYS.filter((k) => !st.key.has(k) && !st.back.has(k)).map((k) => "指摘 " + k)),
    wait = [...st.back.keys()].filter((k) => !k.startsWith("c:") && !st.key.has(k) && k[0] !== "?")
  add({
    t: "call",
    n: st.n + 1,
    time: t,
    findings: fs1.length,
    checks: cs.length,
    ok: ok.length,
    same: same.length,
    ng: ng.length,
    cng: c.ng.length,
    left: left.length,
    ms: Date.now() - t0,
  })
  const o = ab ? [ab] : []
  if (ok.length) o.push("受け取った指摘：" + ok.join("、"))
  if (same.length) o.push("もう受け取っているもの：" + same.join("、"))
  if (c.ok) o.push(`受け取った結果：${c.ok}件`)
  if (ng.length) o.push("書き直すもの（直したものだけを、同じ key で渡す）：\n- " + ng.join("\n- "))
  else if (wait.length) o.push("まだ書き直されていないもの：" + wait.join("、"))
  if (c.ng.length) o.push("書き直す結果：\n- " + c.ng.join("\n- "))
  if (left.length) o.push("結果がまだ無いもの：" + left.join("、"))
  if (!ng.length && !wait.length && !c.ng.length && !left.length)
    o.push(
      st.got.length || st.chk.size
        ? "全部そろった。ほかに書くことがなければ、「終わり」とだけ返す。"
        : "何も渡されていない。指摘が無ければ、「指摘なし」とだけ返す。",
    )
  return o.join("\n")
}
const send = (id, result, error) =>
  process.stdout.write(
    JSON.stringify({ jsonrpc: "2.0", id, ...(error ? { error } : { result }) }) + "\n",
  )
let buf = ""
process.stdin.setEncoding("utf8")
process.stdin.on("data", (d) => {
  buf += d
  let k
  while ((k = buf.indexOf("\n")) >= 0) {
    const l = buf.slice(0, k).trim()
    buf = buf.slice(k + 1)
    if (!l) continue
    let m
    try {
      m = JSON.parse(l)
    } catch {
      continue
    }
    if (m.id === undefined) continue
    if (m.method === "initialize")
      send(m.id, {
        protocolVersion: m.params?.protocolVersion || "2025-06-18",
        capabilities: { tools: {} },
        serverInfo: { name: "out", version: "1.0.0" },
      })
    else if (m.method === "ping") send(m.id, {})
    else if (m.method === "tools/list") send(m.id, { tools: [TOOL] })
    else if (m.method === "tools/call") {
      let t
      try {
        t = DIR ? submit(m.params?.arguments) : "この回では使わない。"
      } catch (e) {
        t = "道具の失敗：" + e.message + "。もう一度、同じものを渡す。"
      }
      send(m.id, { content: [{ type: "text", text: t }] })
    } else send(m.id, null, { code: -32601, message: "method not found" })
  }
})
process.stdin.on("end", () => process.exit(0))
