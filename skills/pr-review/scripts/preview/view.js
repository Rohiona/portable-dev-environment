(() => {
"use strict"

const $ = selector => document.querySelector(selector)
const $$ = selector => [...document.querySelectorAll(selector)]
const d = JSON.parse($("#input").textContent)
const all = d.reviews
const indices = all.map((_, i) => i)
const isPR = d.kind === "pr"
const ref = isPR ? "#" + d.number : d.head.slice(0, 8)
const media = matchMedia("(max-width:760px)")
const h = value => String(value ?? "").replace(/[&<>"']/g, ch =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[ch])
const inline = value => h(value).replace(/`([^`\n]+)`/g, "<code>$1</code>")
const pos = i => String(i + 1).padStart(2, "0")
const count = n => `<span class="count">${h(n)}</span>`

const symbols = {
  pencil:'M4 16L16 4q2-2 4 0t0 4L8 20H4zM14 6l4 4',
  pr:'M5 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4zm0 0v10m0 4a2 2 0 1 0 0-4 2 2 0 0 0 0 4zm14 0a2 2 0 1 0 0-4 2 2 0 0 0 0 4zm0-4V9a4 4 0 0 0-4-4h-4m3-3-3 3 3 3',
  file:'M5 2h9l5 5v15H5zM14 2v6h5',chat:'M6 4h12q3 0 3 3v8q0 3-3 3h-8l-5 4v-4q-2 0-2-3V7q0-3 3-3z',
  files:'M8 4H4a1 1 0 0 0-1 1v16h12v-3M9 2h8l4 4v11H9zM15 7v6m-3-3h6M6 16h3',
  lock:'M6 10h12q2 0 2 2v8H4v-8q0-2 2-2zM7 10V7a5 5 0 1 1 10 0v3M12 14v2',
  note:'M4 3h16v18H4zM8 8h8M8 12h8M8 16h4',
  copy:'M9 9h12v12H9zM5 15H3V3h12v2',
  bot:'M5 7h14q2 0 2 2v8q0 2-2 2H5q-2 0-2-2V9q0-2 2-2zM12 7V3M9 12v2m6-2v2M1 12v3m22-3v3',
  check:'M4 12l5 5L20 6',checked:'M9 12l2 2 4-4M22 12a10 10 0 1 0-20 0 10 10 0 0 0 20 0Z',
  side:'M3 4h18v16H3zM10 4v16',plus:'M5 12h14M12 5v14',search:'M17 10a7 7 0 1 0-14 0 7 7 0 0 0 14 0zm-2 5 6 6',
  folder:'M2 5h8l2 2h10v13H2z',commit:'M2 12h5m10 0h5M17 12a5 5 0 1 0-10 0 5 5 0 0 0 10 0z',
  down:"M6 9l6 6 6-6", up:"M6 15l6-6 6 6",
  pause:'M9 6v12M15 6v12M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0',x:'M6 6l12 12M6 18L18 6',download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',list:'M9 6h12M9 12h12M9 18h12M3 6h.5M3 12h.5M3 18h.5'
}

function icon(name, size = 16) {
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24"
    fill="${name === "folder" ? "currentColor" : "none"}" stroke="currentColor" stroke-width="1.85"
    stroke-linecap="round" stroke-linejoin="round"><path d="${symbols[name]}"/></svg>`
}

function button(action, label, body, cls = "btn icon", attrs = "") {
  return `<button type="button" class="${cls}" title="${h(label)}" aria-label="${h(label)}"
    data-action="${h(action)}" ${attrs}>${body}</button>`
}

function previewText(text) {
  const span = s => inline(s).replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
  return text.split(/\n\s*\n/).map(s => `<p>${span(s)}</p>`).join("")
}

const choices = {pending: "未判断", include: "採用", hold: "保留", skip: "見送り"}
const choiceIcons = {pending: "chat", include: "checked", hold: "pause", skip: "x"}
const categories = Object.entries(d.categories)
const allowed = k => typeof k === "string" && Object.hasOwn(d.categories, k)
const stripTags = text => text.replace(/^\s*(?:\[(?:MUST|IMO|PROPOSAL|NITS|CHECK|要確認)\](?!\()\s*)+/u, "")
const labelled = ({category, body}) => `[${d.categories[category]}] ${stripTags(body)}`
const canSave = body => Boolean(stripTags(body).trim()) && body.length <= 65536
const lineLabel = c => c.line ? (c.side === "LEFT" ? "削除前 " : "") + "L" + c.line : "差分の該当行なし"
const pathLine = c => [c.file, lineLabel(c)].filter(Boolean).join(" ")
const fileByPath = new Map(d.files.map((f, i) => [f.path, i]))
const hit = (c, row) => c.line && (c.side === "LEFT" ? row.t === "-" && row.o === c.line :
                                                       row.t === "+" && row.n === c.line)
const anchors = all.map(c => {
  const f = d.files[fileByPath.get(c.file)]
  return f?.hunks.find(p => p.lines.some(r => hit(c, r)))
})

let tab = "grades", filter = "all", group = "all", query = "", active = null
let wide = media.matches, editing = null, noticeTimer
const modal = $("#confirm")
function toast(message) {
  $("#notice").textContent = message
  $("#notice").classList.add("show")
  clearTimeout(noticeTimer)
  noticeTimer = setTimeout(() => $("#notice").classList.remove("show"), 2700)
}

// Row numbers are display positions. Keep edits by review version and topic key;
// an updated page may reorder the cards or assign a previous position to a new topic.
const legacyKey = "pr-review|preview-v1|" + d.fingerprint
const stable = typeof d.storageId === "string" && d.storageId &&
  all.every(c => typeof c.revision === "string" && c.revision && c.key) &&
  new Set(all.map(c => c.key)).size === all.length
const storageKey = stable ? "pr-review|preview-v2|" + d.storageId : legacyKey
let state = {
  items: Object.fromEntries(all.map(c => [c.id, {choice: "pending", body: c.body, category: c.category}])),
  finalized: null,
}
const record = c => state.items[c.id]
const selected = () => all.filter(c => record(c).choice === "include")
const total = key => key === "all" ? all.length : all.filter(c => record(c).choice === key).length

function serialize(next) {
  if (!stable) return JSON.stringify(next)
  const items = Object.fromEntries(all.map(c => [c.key, {...next.items[c.id], revision: c.revision}]))
  return JSON.stringify({items, finalized: next.finalized})
}

function restore(saved, legacy) {
  if (!saved?.items || typeof saved.items !== "object" || Array.isArray(saved.items) ||
      !(saved.finalized === null || Number.isFinite(saved.finalized))) throw Error()
  const items = {...state.items}
  let reset = 0
  for (const c of all) {
    const key = legacy ? c.id : c.key
    const item = Object.hasOwn(saved.items, key) ? saved.items[key] : null
    if (!legacy && item?.revision !== c.revision) {
      reset++
      continue
    }
    if (typeof item?.body !== "string" || !allowed(item.category) ||
        typeof item.choice !== "string" || !Object.hasOwn(choices, item.choice) ||
        (item.choice === "include" && !canSave(item.body))) throw Error()
    const locked = c.mockBlocked && item.category !== "CHECK"
    items[c.id] = {body: item.body, category: locked ? "CHECK" : item.category,
                   choice: locked ? "pending" : item.choice}
    if (locked) reset++
  }
  const changed = reset > 0 || Object.keys(saved.items).length !== all.length
  state = {items, finalized: changed ? null : saved.finalized}
  if (changed) updateNotice = reset ? "追加・変更された " + reset + " 件は未判断です。" : "候補が減りました。"
  return changed
}

let previous, storageWarning = "", updateNotice = ""
try {
  previous = localStorage.getItem(storageKey)
  const old = stable && previous === null
  const raw = old ? localStorage.getItem(legacyKey) ??
    (d.legacyFingerprint ? localStorage.getItem("pr-review|preview-v1|" + d.legacyFingerprint) : null) : previous
  if (raw !== null) {
    const changed = restore(JSON.parse(raw), !stable || old)
    // Persist invalidations so reintroducing a removed candidate cannot revive an approval.
    if (stable && (changed || old)) store(state)
  }
  localStorage.setItem(storageKey + "|test", "1")
  localStorage.removeItem(storageKey + "|test")
} catch {
  storageWarning = "ブラウザの保存領域が使えません。閉じる前に確定分をダウンロードしてください。"
}

function store(next) {
  if (!storageWarning) {
    try {
      // Keep the unsaved edit available if a second tab changed this same review.
      if (localStorage.getItem(storageKey) !== previous) {
        toast("別のタブで更新されています。編集中の文面を控えて再読み込みしてください。")
        return false
      }
      const json = serialize(next)
      localStorage.setItem(storageKey, json)
      previous = json
    } catch {
      storageWarning = "保存できませんでした。閉じる前に確定分をダウンロードしてください。"
    }
  }
  if (next !== state) updateNotice = ""
  state = next
  return true
}

function asMarkdown() {
  return [`# ${d.repository} ${ref}　レビューコメント案`, "", "対象 " + d.head + "　未投稿", "",
    ...selected().flatMap(c => [`## ${c.key}　${c.label}`, "", "`" + pathLine(c) + "`", "",
      labelled(record(c)), ""])].join("\n")
}

function download() {
  const blob = new Blob([asMarkdown()], {type: "text/markdown;charset=utf-8"})
  const link = document.createElement("a")
  link.href = URL.createObjectURL(blob)
  link.download = `${d.repo}-${isPR ? d.number : ref}-review.md`.replace(/[\\/:*?"<>|]/g, "_")
  document.body.append(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(link.href), 1200)
}

// Stable discussion IDs use the recorded topic key, never the visible position.
// Build a command from validated identifiers only. No draft, title or PR code
// enters the deep link, even when the text is edited in this browser.
const discussion = $("#discussion")
const reference = c => d.run + "/" + c.key
function starter(c) {
  if (!/^[a-z0-9][a-z0-9_-]{0,85}$/.test(d.run) ||
      !/^(?:[a-z0-9_-]+-[1-9][0-9]*|相談[1-9][0-9]*)$/.test(c.key)) return ""
  const store = /^evidence\/(?:[a-zA-Z0-9_-]{1,90}\/){1,4}runs$/.test(d.storeHint || "") ?
    "PR_REVIEW_RUNS=~/.local/share/pr-review/" + d.storeHint + " " : ""
  return "レビュー候補 " + reference(c) + " について相談です。\n" +
    "\u0060" + store + "pr-review inspect " + reference(c) + "\u0060 で根拠を確認し、" +
    "実際の影響と今回の修正が必要かを教えてください。コードの変更や投稿はしないでください。"
}

function discussionActions(i) {
  const c = all[i], id = reference(c)
  return `<div class="discussion-actions">
    ${button("copy-id:" + i, "候補IDをコピー　" + id,
      "<code>" + h(c.key) + "</code>" + icon("copy", 13) + "IDをコピー", "ref-copy")}
    ${starter(c) ? button("discuss:" + i, c.key + " についてCodexで相談",
      icon("chat", 14) + "Codexで相談", "discuss", 'aria-haspopup="dialog"') : ""}
  </div>`
}

function showDiscussion(i) {
  const c = all[i], prompt = starter(c)
  const current = typeof d.thread === "string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(d.thread)
  const thread = current && prompt ? `<a class="btn return-chat" href="codex://threads/${h(d.thread)}"
     data-paste="${i}" rel="noreferrer">相談文をコピーして元の会話を開く</a>` : ""
  const fresh = prompt ? `<a class="btn primary new-chat" href="codex://threads/new?prompt=${h(encodeURIComponent(prompt))}"
    rel="noreferrer">${icon("chat",15)}新しい会話で相談</a>` : ""
  discussion.innerHTML = `<div class="modal-head row">
    <strong id="discussion-title">Codexで相談</strong><span class="spacer"></span>
    ${button("dismiss-chat","閉じる",icon("x"))}</div>
    <div class="modal-in"><strong>${h(c.label)}</strong>
      <div class="discussion-id"><code>${h(reference(c))}</code></div>
      ${prompt ? `<p class="starter">${h(prompt)}</p>
      <p class="muted small">新しい会話には相談文が入ります。${thread ? "元の会話では貼り付けてください。" : ""}送信はご自身で行います。画面での編集や採否は含みません。</p>
      <p class="muted small">アプリが開かない場合は相談文をコピーして、チャットに貼り付けてください。</p>` : ""}
      <div role="status" class="copy-status"></div></div>
    <div class="modal-actions">${prompt ? button("copy-starter:"+i,"相談文をコピー",icon("copy",14)+"相談文をコピー","btn") : ""}
      ${thread}${fresh}</div>`
  if (!discussion.open) discussion.showModal()
}

async function copyText(text, message = "コピーしました", idButton = null) {
  let ok = false
  try {
    await navigator.clipboard.writeText(text)
    ok = true
  } catch {
    const box = document.createElement("textarea")
    box.value = text
    box.style.cssText = "position:fixed;left:-200vw"
    const parent = discussion.open ? discussion : modal.open ? modal : document.body
    parent.append(box)
    box.select()
    try { ok = document.execCommand("copy") } catch {}
    box.remove()
  }
  if (idButton) {
    const actions = idButton.closest(".discussion-actions")
    if (!actions?.isConnected) return
    actions.querySelector(".manual-id")?.remove()
    if (!ok) {
      const field = document.createElement("input")
      field.className = "manual-id"
      field.readOnly = true
      field.value = text
      field.setAttribute("aria-label", "手動コピー用の候補ID")
      actions.append(field)
      field.focus()
      field.select()
      return toast("自動コピーができません。選択したIDをコピーしてください。")
    }
  }
  const outcome = ok ? message : "コピーできませんでした。文字を選択してコピーしてください。"
  if (discussion.open) discussion.querySelector(".copy-status").textContent = outcome
  else toast(outcome)
}

function renderHeader() {
  const name = isPR ? "Pull request" : "コミット"
  document.title = `${d.repo} ${ref} · レビューコメント案`
  $("#top").innerHTML = `<div class="navtop"><span class="logo">${icon(d.kind, 20)}</span>
    <b class="cut">${h(d.repository)}</b><span class="desktop sep">/</span><span class="desktop">${name}</span>
    <span class="local">${icon("lock", 14)} ローカルプレビュー</span></div>`
  const warnings = []
  if (!d.hasDrafts) warnings.push("コメント案が指定されていないため、元の候補を表示しています。採用前に文面を確認してください。")
  if (d.viewCount === 9) warnings.push("9観点の記録です。アクセシビリティの区分は原文からの推定で、10観点での再評価は行っていません。")
  $("#heading").innerHTML = `<h1>${h(d.title || name)} <span class="ref">${h(ref)}</span></h1>
    <div class="row info"><span class="refchip">${h(d.base.slice(0, 8))}</span> → <span class="refchip">${h(d.head.slice(0, 8))}</span>
      <span>${d.viewCount ? h(d.viewCount) + "観点" : "観点数の記録なし"}</span>
      <span>レビュー ID　${h(d.run)}</span></div>
    ${d.change ? `<p class="change">${inline(d.change)}</p>` : ""}
    ${warnings.length ? `<div class="warning">${warnings.join("<br>")}</div>` : ""}`
}

function stats(additions, deletions) {
  return `<span class="stats"><span class="positive">+${h(additions)}</span><span class="negative">−${h(deletions)}</span></span>`
}

function tabs() {
  const notesCount = d.questions.length + d.omitted.length + d.unresolved.length
  const names = [["grades", "list", "区分一覧", all.length], ["comments", "chat", "コメント案", all.length],
    ["files", "files", "変更ファイル", d.files.length], ["notes", "note", "確認メモ", notesCount]]
  $("#tabs").innerHTML = names.map(([id, symbol, name, n]) =>
    button("tab:" + id, name, icon(symbol) + name + count(n), "tab" + (tab === id ? " active" : ""),
      `aria-pressed="${id === tab}"`)).join("") + stats(...d.totals)
}

function summary() {
  const n = selected().length, chosen = all.length - total("pending")
  const reviewLabel = state.finalized ? "確定内容を見る" : "採用分を確認"
  const help = editing ? "先に編集を保存するかキャンセルしてください" : n ? reviewLabel : "採用したコメントがありません"
  $("#actions").innerHTML = button("rail", "一覧の表示を切り替える", icon("side"), "btn icon", `aria-expanded="${!wide}"`) +
    `<div class="progress-label"><b>${chosen} / ${all.length}</b> 判断済み
      <progress class="track" aria-label="判断済み" max="${all.length || 1}" value="${chosen}"></progress></div>
     <span class="desktop muted">${icon("lock", 13)} 確定しても投稿されません</span><span class="spacer"></span>` +
    (["comments", "files"].includes(tab) && order().length ?
      button("prev", "前のコメント", icon("up"), "btn icon desktop") +
      button("next", "次のコメント", icon("down"), "btn icon desktop") : "") +
    button("review", help, icon(state.finalized ? "checked" : "list", 15) + reviewLabel + count(n),
      "btn primary review-btn", editing || !n ? "disabled" : "")
  $("#page").classList.toggle("wide", wide)
  $("#statusbar").innerHTML = (updateNotice ? `<span>${h(updateNotice)}</span>` : "") + (state.finalized ?
    `<span>${icon("checked", 14)} 確定済み ${h(new Date(state.finalized).toLocaleString("ja-JP"))}</span>` : "") +
    (storageWarning ? `<strong class="danger">${h(storageWarning)}</strong>` : "判断と編集はこのブラウザに保存") +
    '<span class="mobile">投稿なし</span>'
}

function filetree() {
  let folder = "", result = ""
  d.files.forEach((f, i) => {
    if (!f.path.toLowerCase().includes(query.toLowerCase())) return
    const dir = f.path.split("/").slice(0, -1).join("/")
    if (dir !== folder) {
      folder = dir
      result += `<div class="folder" title="${h(dir)}">${icon("folder", 15)}<span class="cut">${h(dir || "/")}</span></div>`
    }
    const n = all.filter(c => c.file === f.path).length
    result += button("file:" + i, f.path, icon("file", 14) +
      `<span class="cut">${h(f.path.split("/").at(-1))}</span>` + (n ? count(n) : ""), "leaf")
  })
  $("#tree").innerHTML = result || '<p class="small">該当するファイルがありません。</p>'
}

function rail() {
  const old = $("#rail").scrollTop
  $("#rail").innerHTML = `<div class="sidebar"><h3 class="row">コメント案 ${count(all.length)}</h3>` +
    all.map((c, i) => {
      const {choice} = record(c)
      return button("jump:" + i, `${c.key} ${c.label}（${choices[choice]}）`,
        `<span class="idx">${pos(i)}</span><span>${h(c.label)}</span>
         <span class="where tone-${choice}" title="${choices[choice]}">${icon(choiceIcons[choice], 15)}</span>`,
        "jump", `aria-current="${active === i}"`)
    }).join("") + `</div><h3 class="row">変更ファイル ${count(d.files.length)}</h3>
      <label class="search">${icon("search", 15)}
        <input type="search" placeholder="ファイルを検索" aria-label="ファイルを検索" value="${h(query)}"></label>
      <div id="tree"></div>`
  filetree()
  $("#rail").scrollTop = old
}

const axis = c => [c.primary, c.axisName].filter(Boolean).map(h).join(" · ")
const tag = k => `<span class="tag tag-${h(k)}">${h(d.categories[k])}</span>`
const advice = c => `<span class="advice" data-result="${h(c.verification)}">${h(c.verification)}</span>`
const options = selected => categories.map(([k, v]) =>
  `<option value="${h(k)}" ${k === selected ? "selected" : ""}>${h(v)}</option>`).join("")

function labelPicker(i, compact = false) {
  const c = all[i], value = editing?.i === i ? editing.category : record(c).category
  if (c.mockBlocked) {
    return `<div class="category-line">${tag("CHECK")}<span class="muted small">${icon("lock", 12)} 再検証待ち</span>
      ${compact ? "" : `<span class="axis">${axis(c)}</span>`}</div>`
  }
  const reset = value === c.category ? '<span class="muted auto">自動</span>' :
    button("auto:" + i, "自動区分の " + d.categories[c.category] + " に戻す", "自動に戻す", "undo reset-label")
  return `<div class="category-line">
    <select data-label="${i}" aria-label="${h(c.key)} のコメント区分" class="classification tag-${h(value)}">
      ${options(value)}</select>${reset}${compact ? "" : `<span class="axis">${axis(c)}</span>`}</div>`
}

function matrix() {
  const visible = indices.filter(i => group === "all" || record(all[i]).category === group)
  const row = i => {
    const c = all[i], {choice} = record(c)
    return `<div class="matrix-row" data-row="${i}"><div>
      ${button("jump:" + i, c.label, `<span class="serial">${pos(i)}</span>${h(c.label)}`, "row-title")}
      <div class="matrix-axis">${discussionActions(i)}${axis(c)} <span class="tone-${choice}">${choices[choice]}</span></div></div>
      ${labelPicker(i, true)}<div class="recom">${advice(c)}</div></div>`
  }
  return `<section class="matrix">
    <div class="row title-line"><h2>コメント区分</h2><span class="muted">${visible.length} / ${all.length}件</span>
      <span class="spacer"></span><select class="group-filter" aria-label="区分で絞り込み">
      <option value="all">すべての区分</option>${options(group)}</select></div>
    <section class="class-counts" aria-label="現在のコメント区分">${categories.map(([k, v]) =>
      `<span class="tag tag-${h(k)}">${h(v)} <b data-total="${h(k)}">${all.filter(c => record(c).category === k).length}</b></span>`
    ).join("")}</section>
    <details class="guide"><summary>観点と自動区分のルール</summary>
      <p>自動区分の件数　${categories.map(([key, name]) => h(name) + " " + h(d.summary[key] ?? 0)).join("　")}</p>
      ${d.rules.map(([key, rule, desc]) =>
        `<div class="mapping"><b>${h(key)}</b><span>${h(rule)}</span><span>${h(desc)}</span></div>`).join("")}
      <p class="muted">${Object.entries(d.axisNames).map(([k, v]) => h(k) + " " + h(v)).join("　")}</p>
      <p>区分を変えても独立検証の結果と採否は変わりません。タイトルから判断材料を確認できます。</p>
    </details>
    <div class="matrix-head"><span>コメント・主な観点</span><span>コメント区分</span><span>独立検証</span></div>
    ${visible.map(row).join("") || '<div class="empty muted">該当するコメントはありません。</div>'}</section>`
}

function evidence(c) {
  const similar = c.group ? indices.filter(i => all[i] !== c && all[i].group === c.group) : []
  const text = (label, value) => value ? `<p><b>${label}</b><br>${inline(value)}</p>` : ""
  const correction = c.correction ? `<p><b>訂正の根拠</b>
    <br>操作　<code>${h(c.correction.operation)}</code>
    <br>保存結果　<code>${h(c.correction.outcome)}</code></p>` : ""
  const context = [c.auditNote, c.original].includes(c.context) ? "" : c.context
  const fact = c.fact && ![c.state, c.verification].includes(c.fact) ? "（" + h(c.fact) + "）" : ""
  const links = c.paths.map(p => {
    const index = fileByPath.get(p.file)
    if (index == null) return ""
    const side = p.side || (p.file === c.file && p.line === c.line ? c.side : "RIGHT")
    const line = p.line ? (side === "LEFT" ? "o" : "n") + p.line : ""
    return button(`source:${index}:${line}`, "差分で見る " + p.file, icon("file", 14) + h(p.file) +
      (p.line ? "　" + h(lineLabel({...p, side})) : ""), "ref-link")
  }).join("")
  return `<section class="evidence" aria-label="判断材料">
    <h4 class="row">${icon("note", 14)} 判断材料</h4>
    <div class="audit-line"><span>元の検証　${h(c.state || "記録なし")}${c.verification === "未評価" ? fact : ""}</span>
      <span>独立検証　${advice(c)}${c.verification === "未評価" ? "" : fact}</span>
      <span>自動区分　${tag(c.category)}</span></div>
    ${text("区分の根拠", c.basis)}${text("独立検証の理由", c.auditNote)}${correction}
    ${similar.length ? `<p>同じ原因の候補　${similar.map(i =>
      button("jump:" + i, all[i].label, h(all[i].key) + "へ", "undo")).join("")}</p>` : ""}
    ${text("確認のポイント", context)}${text("元の相談", c.original)}
    ${text("関連する観点", c.axes.join(" ・ "))}
    ${c.refs.length ? `<p><b>根拠</b><br>${c.refs.map(h).join("<br>")}</p>` : ""}
    <div class="links">${links}</div></section>`
}

function decisionButtons(i) {
  const {choice} = record(all[i])
  return `<div class="decisions" role="group" aria-label="コメントの判断">` +
    ["include", "hold", "skip"].map(k => button(`choose:${i}:${k}`, choices[k],
      icon(choiceIcons[k], 14) + choices[k], "btn decide tone-" + k, `aria-pressed="${choice === k}"`)).join("") +
    (choice === "pending" ? "" : button(`choose:${i}:pending`, "判断を戻す", "取り消す", "undo")) + "</div>"
}

function editBody(i) {
  const {mode, body} = editing
  return `<div class="editor"><div class="editor-head">${[["write", "編集"], ["preview", "プレビュー"]].map(
    ([k, text]) => button(`mode:${i}:${k}`, text, text, "editor-tab", `aria-pressed="${mode === k}"`)).join("")}
    <span class="spacer"></span>${button("reset:" + i, "元の案に戻す", "元の案に戻す", "undo")}</div>
    ${mode === "write" ? `<textarea aria-label="コメント本文" spellcheck="false" maxlength="65536" rows="5">${h(body)}</textarea>` :
      `<div class="c-body">${previewText(labelled(editing))}</div>`}
    <div class="editor-actions">${button("cancel:" + i, "編集をキャンセル", "キャンセル", "btn")}
      <span class="spacer"></span>${button("save:" + i, "本文を保存", "保存", "btn", "data-save")}
      ${button("accept:" + i, "保存して採用", "保存して採用", "btn primary", "data-save")}</div></div>`
}

function review(i) {
  const c = all[i], item = record(c), editingNow = editing?.i === i
  const status = item.choice === "include" && state.finalized ? "確定済み" : choices[item.choice]
  return `<article id="comment-${i}" data-id="${i}" class="thread ${active === i ? "current" : ""}">
    <div class="comment"><div class="c-head"><span class="avatar">${icon("bot")}</span>
      <strong>${h(c.label)}</strong>
      <span class="badge tone-${item.choice}">${status}</span>
      ${item.body !== c.body ? '<span class="muted desktop">編集済み</span>' : ""}
      <span class="spacer"></span>${button("copy:" + i, "コメントをコピー", icon("copy", 15), "copy")}
      ${editingNow ? "" : button("edit:" + i, "コメントを編集", icon("pencil", 14) + "<span>編集</span>", "edit")}
    </div><div class="thread-tools">${labelPicker(i)}${discussionActions(i)}</div>
    ${editingNow ? editBody(i) : `<div class="c-body">${previewText(labelled(item))}</div>`}
    ${editingNow ? "" : `<div class="c-foot"><span class="muted">未投稿</span><span class="spacer"></span>${decisionButtons(i)}</div>`}
    ${evidence(c)}</div></article>`
}

function fileTop(f, i) {
  return `<header class="filetop">
    ${button("collapse", "差分の表示を切り替える", icon("down"), "twist", 'aria-expanded="true"')}
    <span class="path">${h(f.path)}</span>
    ${button("path:" + fileByPath.get(f.path), "ファイルパスをコピー", icon("copy", 14), "copy")}
    ${i == null ? stats(f.additions, f.deletions) : `<span class="badge">${h(lineLabel(all[i]))}</span>`}</header>`
}

const codeBlock = rows => rows ? `<div class="diff"><div class="lines">${rows}</div></div>` : ""
const hunk = p => `<div class="hunk"><span>⋯</span><span class="cut">${h(p.header)}</span></div>`
function codeRow(r, mark, file) {
  const cls = r.t === "+" ? "add" : r.t === "-" ? "del" : ""
  const id = file == null ? "" : `id="f${file}-${r.n ? "n" + h(r.n) : "o" + h(r.o)}"`
  return `<div ${id} class="line ${cls}${mark ? " mark" : ""}"><span class="ln">${h(r.o || "")}</span><span class="ln">${h(r.n || "")}</span><span class="sign">${h(r.t)}</span><span class="src">${h(r.s)}</span></div>`
}

function missing(i) {
  const c = all[i]
  return `<div class="missing"><span class="path">${h(c.file || "ファイル未特定")}</span>
    <span class="badge amber">差分の該当行なし</span></div>${review(i)}`
}

function around(i) {
  const c = all[i], f = d.files[fileByPath.get(c.file)], p = anchors[i]
  let contents = missing(i)
  if (p) {
    const at = p.lines.findIndex(r => hit(c, r))
    const rows = p.lines.slice(Math.max(0, at - 4), at + 1).map(r => codeRow(r, hit(c, r))).join("")
    contents = `${fileTop(f, i)}<div class="filebody">${hunk(p)}${codeBlock(rows)}${review(i)}
      <div class="filehint">${button("show:" + i, "全差分で見る", icon("files", 14) + " 全差分で見る", "")}</div></div>`
  }
  return `<section class="file" id="focus-${i}">${contents}</section>`
}

function whole(f, i) {
  const related = indices.filter(j => all[j].file === f.path)
  let content = ""
  for (const p of f.hunks) {
    let rows = ""
    content += hunk(p)
    for (const r of p.lines) {
      const hits = related.filter(j => hit(all[j], r))
      rows += codeRow(r, hits.length, i)
      if (hits.length) {
        content += codeBlock(rows) + hits.map(review).join("")
        rows = ""
      }
    }
    content += codeBlock(rows)
  }
  if (!content) content = '<p class="empty muted">表示できる差分行がありません。</p>'
  return `<section class="file" id="file-${i}">${fileTop(f)}<div class="filebody">
    ${content}${related.filter(j => !anchors[j]).map(missing).join("")}</div></section>`
}

function notes() {
  const section = (items, title) => `<section class="panel"><h2 class="row">${title}${count(items.length)}</h2>
    ${items.map(x => `<details><summary>${h(x.id)}　${inline(x.title)}　<span class="sub">${h(x.result)}</span></summary>
      <p>${inline(x.reason || x.fact || x.note)}</p>
      ${(x.refs || []).map(r => `<div class="mono small">${h(r)}</div>`).join("")}</details>`).join("")}</section>`
  return section(d.questions, "機械の問い") + section(d.omitted, "候補外") + section(d.unresolved, "未確認の観点")
}

function order() {
  if (tab === "files") {
    const file = c => fileByPath.get(c.file) ?? d.files.length
    const line = c => c.line ?? Infinity
    return indices.slice().sort((i, j) => file(all[i]) - file(all[j]) || line(all[i]) - line(all[j]))
  }
  return indices.filter(i => filter === "all" || record(all[i]).choice === filter)
}

function filterBar() {
  return '<div class="filters">' + Object.entries({all: "すべて", ...choices}).map(([k, label]) =>
    button("filter:" + k, label, label + count(total(k)), "filter tone-" + k, `aria-pressed="${filter === k}"`))
    .join("") + "</div>"
}

function render() {
  if (tab === "comments" && !order().includes(active)) active = order()[0] ?? null
  tabs()
  summary()
  rail()
  let content
  if (tab === "comments") {
    content = filterBar() + (order().map(around).join("") ||
      '<section class="panel empty">該当するコメントはありません。</section>')
  } else if (tab === "files") {
    content = d.files.map(whole).join("") + indices.filter(i => !fileByPath.has(all[i].file)).map(around).join("")
    if (!content) content = '<section class="panel empty">変更ファイルはありません。</section>'
  } else if (tab === "grades") content = matrix()
  else content = notes()
  $("#view").innerHTML = content
}

function reviewModal() {
  const rows = selected(), done = Boolean(state.finalized)
  if (!rows.length || editing) return
  modal.innerHTML = `<header class="modal-head row">
    <b id="confirmation-title">${done ? "確定したコメント" : "採用したコメントの確認"}</b>${count(rows.length)}
    <span class="spacer"></span>${button("back", "閉じる", icon("x"), "twist")}</header>
    <div class="modal-in"><div class="confirm-summary"><b>${h(d.repository)} ${h(ref)}</b><span class="refchip">${h(d.head.slice(0, 8))}</span></div>
    <p class="muted">未判断 ${total("pending")}件 ・ 保留 ${total("hold")}件 ・ 見送り ${total("skip")}件は含めません。</p>
    <div class="local-note">${icon("lock", 15)}<span>${done ? "採用した内容を確定しました。" : "採用した内容を手元で確定します。"}
      GitHub には投稿されません。${h(storageWarning)}</span></div>
    ${rows.map(c => `<section class="final-entry"><div class="row"><strong>${h(c.key)}　${h(c.label)}</strong>
      <span class="spacer"></span>${button("revise:" + all.indexOf(c), "このコメントを編集", icon("pencil", 13) + "編集", "btn")}</div>
      <div class="modal-path">${h(pathLine(c))}</div><div class="c-body">${previewText(labelled(record(c)))}</div></section>`).join("")}
    </div><footer class="modal-actions">${button("back", "確認を閉じる", done ? "閉じる" : "戻る", "btn")}
    ${done ? button("copy-final", "確定分をコピー", icon("copy", 14) + "コピー", "btn") +
      button("download", "Markdownで保存", icon("download", 15) + "Markdownで保存", "btn primary") :
      button("finalize", "採用したコメントを手元で確定", icon("check", 15) + rows.length + "件を確定", "btn primary")}</footer>`
  if (!modal.open) modal.showModal()
  $(".modal-in").scrollTop = 0
}

function show(el) {
  if (!el) return
  const parent = el.closest(".collapsed")
  if (parent) {
    parent.classList.remove("collapsed")
    parent.querySelector(".filebody").hidden = false
    parent.querySelector(".twist").setAttribute("aria-expanded", "true")
  }
  el.scrollIntoView({block: "start"})
}

function mark(i) {
  active = i
  $$(".jump").forEach(b => b.setAttribute("aria-current", b.dataset.action === "jump:" + i))
  $$(".thread").forEach(c => c.classList.toggle("current", Number(c.dataset.id) === i))
}

function jump(i) {
  if (!all[i]) return
  if (!["comments", "files"].includes(tab) || !order().includes(i)) {
    tab = "comments"
    filter = "all"
    render()
  }
  if (media.matches) { wide = true; summary() }
  mark(i)
  show($("#focus-" + i) || $("#comment-" + i))
  try { history.replaceState(null, "", "#" + encodeURIComponent(all[i].id)) } catch {}
  const link = $('.jump[aria-current="true"]'), bar = $("#rail")
  if (link && bar.offsetHeight && (link.offsetTop < bar.scrollTop ||
    link.offsetTop + link.offsetHeight > bar.scrollTop + bar.offsetHeight)) bar.scrollTop = link.offsetTop - 52
}

function replaceOne(i) {
  const el = $("#comment-" + i)
  if (el) el.outerHTML = review(i)
  summary()
}

function dirty() {
  if (!editing) return false
  const item = record(all[editing.i])
  return editing.body !== item.body || editing.category !== item.category
}

function canLeave() {
  if (!editing) return true
  if (dirty() && !window.confirm("保存していない編集を破棄しますか？")) return false
  const i = editing.i
  editing = null
  replaceOne(i)
  return true
}

function inputState() {
  for (const b of $$("[data-save]")) b.disabled = !canSave(editing.body)
}

function editorView(i) {
  replaceOne(i)
  inputState()
  const box = $("#comment-" + i + " textarea")
  if (box) {
    box.value = editing.body
    box.focus({preventScroll: true})
    box.setSelectionRange(box.value.length, box.value.length)
  }
  const area = $("#comment-" + i + " .editor")
  if (area.getBoundingClientRect().bottom > innerHeight - 22) area.scrollIntoView({block: "center"})
}

function startEdit(i) {
  editing = {i, ...record(all[i]), mode: "write"}
  mark(i)
  editorView(i)
}

function saveItem(i, choice, body, category = record(all[i]).category) {
  const c = all[i], prev = record(c)
  if (!allowed(category) || (c.mockBlocked && category !== "CHECK")) return
  if (editing?.i === i) body = stripTags(body)
  if ((choice === "include" || editing) && !canSave(body)) return toast("本文は1〜65,536文字で入力してください。")
  const changed = choice !== prev.choice || body !== prev.body || category !== prev.category
  const wasFinal = Boolean(state.finalized)
  if (changed && !store({items: {...state.items, [c.id]: {body, choice, category}}, finalized: null})) return
  editing = null
  if (tab === "grades") {
    const open = $(".guide").open
    $("#view").innerHTML = matrix()
    $(".guide").open = open
  } else if (tab === "comments" && filter !== "all" && filter !== choice) {
    active = order().find(j => j > i) ?? order().at(-1)
    render()
    if (active != null) jump(active)
  } else {
    if (wasFinal && changed) $$(".thread").forEach(el => { el.outerHTML = review(Number(el.dataset.id)) })
    else replaceOne(i)
    if ($(".filters")) $(".filters").outerHTML = filterBar()
    mark(i)
    rail()
  }
  summary()
  toast(wasFinal && changed ? "内容が変わりました。もう一度確定してください。" :
    category !== prev.category ? "区分を " + d.categories[category] + " に変更しました" : "判断と本文を保存しました")
}

function changeLabel(i, category) {
  if (!allowed(category) || all[i].mockBlocked) return
  const item = record(all[i])
  if (editing?.i === i) {
    editing.category = category
    editorView(i)
  } else if (canLeave()) saveItem(i, item.choice, item.body, category)
  const picker = $(`select[data-label="${i}"]`) || $(".group-filter")
  if (picker) {
    if (picker.dataset.label) picker.value = editing?.i === i ? editing.category : record(all[i]).category
    picker.focus({preventScroll: true})
  }
}


document.addEventListener("input", e => {
  if (e.target.matches(".search input")) { query = e.target.value; filetree() }
  if (editing && e.target.matches(".editor textarea")) { editing.body = e.target.value; inputState() }
})

document.addEventListener("change", e => {
  if (e.target.matches("select[data-label]")) changeLabel(Number(e.target.dataset.label), e.target.value)
  if (e.target.matches(".group-filter")) {
    group = e.target.value
    const open = $(".guide").open
    $("#view").innerHTML = matrix()
    $(".guide").open = open
    $(".group-filter").focus({preventScroll: true})
  }
})

document.addEventListener("click", e => {
  const link = e.target.closest("#discussion a[data-paste]")
  if (link) {
    const prompt = starter(all[Number(link.dataset.paste)])
    if (prompt) copyText(prompt, "相談文をコピーしました。元の会話に貼り付けてください。")
    return
  }
  const b = e.target.closest("button[data-action]")
  if (!b) return
  const [act, key, opt] = b.dataset.action.split(":"), i = Number(key)
  const c = all[i]
  if (act === "dismiss-chat") return discussion.close()
  if (act === "copy-id") return copyText(reference(c), "候補IDをコピーしました　" + reference(c), b)
  if (act === "discuss") return showDiscussion(i)
  if (act === "copy-starter") return copyText(starter(c), "相談文をコピーしました")
  if (act === "back") return modal.close()
  if (act === "revise") {
    modal.close()
    tab = "comments"
    filter = "all"
    render()
    jump(i)
    return startEdit(i)
  }
  if (act === "finalize") {
    if (!store({...state, finalized: Date.now()})) return modal.close()
    render()
    return reviewModal()
  }
  if (act === "download") return download()
  if (act === "copy-final") return copyText(asMarkdown())
  if (act === "copy") return copyText(labelled(editing?.i === i ? editing : record(c)))
  if (act === "path") return copyText(d.files[i].path)
  if (act === "auto") return changeLabel(i, c.category)
  if (editing?.i === i) {
    if (act === "mode") { editing.mode = opt; return editorView(i) }
    if (act === "reset") {
      if (confirm("元のコメント案に戻しますか？")) { editing.body = c.body; editorView(i) }
      return
    }
    if (act === "cancel") { editing = null; return replaceOne(i) }
    if (act === "save" || act === "accept") {
      return saveItem(i, act === "accept" ? "include" : editing.choice, editing.body, editing.category)
    }
  }
  if (act === "collapse") {
    const sec = b.closest(".file")
    const closed = sec.classList.toggle("collapsed")
    sec.querySelector(".filebody").hidden = closed
    b.setAttribute("aria-expanded", String(!closed))
    return
  }
  if (act === "rail") {
    wide = !wide
    summary()
    if (media.matches && !wide) show($("#rail"))
    return
  }
  if (!canLeave()) return
  if (act === "review") return reviewModal()
  if (act === "edit") return startEdit(i)
  if (act === "choose") {
    const item = record(c)
    return saveItem(i, item.choice === opt ? "pending" : opt, item.body)
  }
  if (act === "tab") {
    tab = key
    try { history.replaceState(null, "", "#" + tab) } catch {}
    render()
    return scrollTo(0, 0)
  }
  if (act === "filter") { filter = key; render(); return show($(".filters")) }
  if (act === "jump") {
    if (tab !== "comments") { tab = "comments"; filter = "all"; render() }
    return jump(i)
  }
  if (act === "source" || act === "file") {
    tab = "files"
    if (media.matches) wide = true
    render()
    const exact = /^[on]\d+$/.test(opt) ? $(`#f${i}-${opt}`) : null
    exact?.classList.add("spot")
    return show(exact || $("#file-" + i))
  }
  if (act === "show") { tab = "files"; render(); return jump(i) }
  if (act === "prev" || act === "next") {
    const o = order(), step = act === "next" ? 1 : -1
    const at = o.includes(active) ? o.indexOf(active) : step === 1 ? -1 : 0
    if (o.length) jump(o[(at + step + o.length) % o.length])
  }
})

document.addEventListener("keydown", e => {
  if (modal.open || discussion.open || e.isComposing) return
  if (editing && e.target.matches("textarea")) {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault()
      $(`[data-action="save:${editing.i}"]`)?.click()
    }
    if (e.key === "Escape") canLeave()
    return
  }
  if (editing || e.target.closest("input,textarea,button,summary,select") || e.ctrlKey || e.altKey || e.metaKey) return
  if (e.key === "j" || e.key === "k") $(`[data-action="${e.key === "j" ? "next" : "prev"}"]`)?.click()
})

window.addEventListener("beforeunload", e => {
  if (dirty()) { e.preventDefault(); e.returnValue = "" }
})

function openHash() {
  const key = location.hash.slice(1)
  const i = all.findIndex(c => key === encodeURIComponent(c.id) ||
    key === encodeURIComponent(c.key) || key === encodeURIComponent(reference(c)))
  if (i >= 0 && canLeave()) jump(i)
  else if (["grades", "files", "comments", "notes"].includes(key) && canLeave()) { tab = key; render() }
}

window.addEventListener("hashchange", openHash)
renderHeader()
render()
if (location.hash) openHash()
})()
