"use strict"

const {JSDOM, VirtualConsole} = require("jsdom")
const fs = require("node:fs")
const path = require("node:path")
const assert = require("node:assert/strict")

const read = name => fs.readFileSync(path.join(__dirname, "../scripts/preview", name), "utf8")
const template = read("layout.html").replace("/*STYLES*/", () => read("view.css"))
  .replace("/*CODE*/", () => read("view.js"))
const unsafe = '</script><img src=x onerror="window.injected=true"><script>'
const file = 'lib/<a>"sample".js'
const cases = ["指摘する", "確認する", "見送る", "未評価"]
const fixture = {
  kind: "pr", repository: "org/example", repo: "example", number: 42, title: "変更 " + unsafe, change: "変更の概要",
  base: "a".repeat(40), head: "b".repeat(40), run: "test", fingerprint: "c".repeat(64),
  viewCount: 10, hasDrafts: true,
  files: [{path: file, additions: 1, deletions: 1, hunks: [{header: "@@ -8,2 +8,2 @@", lines: [
    {o: 8, n: 8, t: " ", s: "function sum() {"},
    {o: 9, n: null, t: "-", s: "  return 0"},
    {o: null, n: 9, t: "+", s: "  return 1 // " + unsafe},
  ]}]}], totals: [1, 1],
  reviews: cases.map((verification, i) => ({
    id: "c" + (i + 1), num: i + 1, key: ["chat-2", "相談7", 'X : "1"', "相談100"][i],
    label: "見出し" + i, file: i === 3 ? "" : file, line: i < 2 ? 9 : null, side: i === 1 ? "LEFT" : "RIGHT",
    body: "コメント案" + i, category: ["MUST", "IMO", "CHECK", "CHECK"][i],
    primary: "A", axisName: "現在の動作", axes: ["現在の動作"], verification, fact: "記録" + i,
    auditNote: "検証の理由" + i, basis: "区分の根拠" + i, context: ["補足", "補足", "経緯", "検証の理由3"][i], original: "経緯",
    correction: i ? null : {operation: "repo/ui:1-2", outcome: "repo/lib:3", kind: "ignored_write"},
    state: "元の状態" + i, group: i < 2 ? "共通" : "", refs: ["repo/" + file + ":9"],
    paths: i < 2 ? [{file, line: 9}] : [],
  })),
  categories: {MUST: "MUST", IMO: "IMO", PROPOSAL: "PROPOSAL", NITS: "NITS", CHECK: "要確認"},
  rules: [["A", "MUST", "現在の不具合"]], axisNames: {A: "現在の動作"}, summary: {MUST: 1, IMO: 1, CHECK: 2},
  questions: [{id: "問い2", title: "問い", result: "反例なし", reason: "理由"}],
  unresolved: [{id: "E1", title: "未確認", reason: "前提が不明"}],
  omitted: [{id: "T1", title: "候補外", reason: "説明", refs: [unsafe]}],
}

function open(data, {mobile = false, saved = {}, hash = ""} = {}) {
  const html = template.replace("__DATA__", () => JSON.stringify(data).replaceAll("<", "\\u003c"))
  const errors = [], virtualConsole = new VirtualConsole()
  virtualConsole.on("jsdomError", e => errors.push(e))
  let copied, downloaded, blob
  const dom = new JSDOM(html, {
    runScripts: "dangerously", virtualConsole, url: (mobile ? "file:///preview.html" : "https://example.invalid/") + hash,
    beforeParse(w) {
      w.matchMedia = () => ({matches: mobile})
      w.scrollTo = w.HTMLElement.prototype.scrollIntoView = () => {}
      w.HTMLDialogElement.prototype.showModal = function() { this.open = true }
      w.HTMLDialogElement.prototype.close = function() { this.open = false }
      w.HTMLAnchorElement.prototype.click = function() { downloaded = this.download }
      w.URL.createObjectURL = data => { blob = data; return "blob:preview" }
      w.URL.revokeObjectURL = () => {}
      w.confirm = () => true
      w.navigator.clipboard = {async writeText(text) { copied = text }}
      w.fetch = () => { errors.push(new Error("unexpected request")) }
      for (const [key, value] of Object.entries(saved)) w.localStorage.setItem(key, value)
    },
  })
  const w = dom.window, doc = w.document
  const $ = selector => doc.querySelector(selector), $$ = selector => [...doc.querySelectorAll(selector)]
  const check = () => {
    assert.deepEqual(errors, [])
    assert.equal(w.injected, undefined)
    assert.equal($$("iframe,img,form,script[src],link,object,embed").length, 0)
  }
  const act = action => {
    const b = $(`[data-action="${action}"]`)
    assert(b && !b.disabled, action)
    b.click()
    check()
  }
  const set = (selector, value) => {
    const el = $(selector)
    el.value = value
    el.dispatchEvent(new w.Event(el.tagName === "SELECT" ? "change" : "input", {bubbles: true}))
    check()
  }
  check()
  assert.match($("meta[http-equiv]").content, /connect-src 'none'/)
  return {w, $, $$, act, set, copied: () => copied, downloaded: () => downloaded, blob: () => blob}
}

async function review(data, mobile) {
  const {w, $, $$, act, set, copied, downloaded, blob} = open(data, {mobile})
  assert.equal($(".ref").textContent, mobile ? "bbbbbbbb" : "#42")
  assert.equal($("#page").classList.contains("wide"), mobile)
  assert.equal(Boolean($(".warning")), mobile)
  if (mobile) {
    assert.match($(".warning").textContent, /9観点/)
    assert.match($(".warning").textContent, /コメント案が指定されていない/)
    assert.match($("#statusbar").textContent, /ダウンロード/)
  }
  assert.equal($$(".matrix-row").length, 4)
  assert.deepEqual($$(".advice").map(x => x.textContent), cases)
  assert.equal($('[data-total="CHECK"]').textContent, "2")
  set('[data-label="1"]', "MUST")
  assert.equal($('[data-total="MUST"]').textContent, "2")
  assert.deepEqual($$(".advice").map(x => x.textContent), cases)
  assert($('[data-action="review"]').disabled)
  set(".group-filter", "MUST")
  assert.equal($$(".matrix-row").length, 2)
  $(".matrix-row .row-title").click()
  assert.equal($$(".thread").length, 4)
  assert.equal($("#focus-0 .mark.add .src").textContent, "  return 1 // " + unsafe)
  assert.equal($("#focus-1 .mark.del .src").textContent, "  return 0")
  assert.equal($$(".missing").length, 2)
  assert.match($("#focus-3 .missing").textContent, /該当行なし/)
  assert.doesNotMatch($("#view").textContent, /Lnull|undefined/)
  assert.match($("#comment-0 .evidence").textContent, /訂正の根拠[\s\S]*操作　repo\/ui:1-2[\s\S]*保存結果　repo\/lib:3/)
  assert.doesNotMatch($("#comment-2 .evidence").textContent, /確認のポイント/)
  assert.doesNotMatch($("#comment-3 .evidence").textContent, /確認のポイント/)
  for (const [i, item] of data.reviews.entries()) {
    const info = $("#comment-" + i + " .evidence")
    assert(info && !info.closest("details,[hidden]"))
    for (const value of [item.verification, item.state, item.auditNote, item.refs[0]]) assert(info.textContent.includes(value))
    assert.equal(Boolean(info.querySelector(".undo")), Boolean(item.group))
  }
  act("auto:1")
  assert.equal($('[data-label="1"]').value, "IMO")
  act("edit:1")
  set('[data-label="1"]', "NITS")
  act("cancel:1")
  assert.equal($('[data-label="1"]').value, "IMO")
  act("edit:1")
  const text = "本文を修正 **確認**\n\n`Tab` " + unsafe
  set("textarea", "[MUST]   ")
  assert($('[data-action="accept:1"]').disabled)
  set("textarea", "[MUST][NITS] " + text)
  set('[data-label="1"]', "PROPOSAL")
  act("mode:1:preview")
  assert.equal($("#comment-1 .c-body code").textContent, "Tab")
  act("mode:1:write")
  assert.equal($("textarea").value, "[MUST][NITS] " + text)
  act("accept:1")
  act("copy:1")
  assert.equal(copied(), "[PROPOSAL] " + text)
  act("choose:2:hold")
  act("choose:0:skip")
  act("filter:include")
  assert.equal($$(".thread").length, 1)
  act("review")
  assert($("#confirm").open)
  assert.equal($$(".final-entry").length, 1)
  assert.match($(".modal-path").textContent, /削除前 L9/)
  act("revise:1")
  set("textarea", text + " 最終")
  act("save:1")
  act("review")
  act("finalize")
  act("copy-final")
  assert(copied().includes("[PROPOSAL] " + text + " 最終"))
  assert(!copied().includes("コメント案0"))
  assert.equal(copied().includes("#42"), !mobile)
  act("download")
  assert.equal(downloaded(), mobile ? "example-bbbbbbbb-review.md" : "example-42-review.md")
  assert.equal(blob().type, "text/markdown;charset=utf-8")
  act("back")
  assert.equal($("#comment-1 .badge").textContent, "確定済み")

  if (!mobile) {
    const saved = {...w.localStorage}
    assert(Object.keys(saved).some(k => k.includes(data.fingerprint)))
    const again = open(data, {saved, hash: "#c2"})
    assert.equal(again.$("#comment-1 .badge").textContent, "確定済み")
    assert.equal(again.$("#comment-2 .badge").textContent, "保留")
    again.w.close()
    const other = open({...data, fingerprint: "d".repeat(64)}, {saved})
    assert(other.$('[data-action="review"]').disabled)
    other.w.close()
  }
  set('[data-label="1"]', "CHECK")
  assert.equal($("#comment-1 .badge").textContent, "採用")
  act("copy:1")
  assert(copied().startsWith("[要確認] "))
  act("show:1")
  assert.equal($$(".thread").length, 4)
  assert.equal($$(".line").length, 3)
  assert.equal($(".line.del").closest(".diff").nextElementSibling.id, "comment-1")
  $("#comment-1 .ref-link").click()
  assert($(".line.del.spot"))
  act("tab:notes")
  assert.equal($$(".panel details").length, 3)
  act("tab:comments")
  act("filter:hold")
  act("choose:2:pending")
  assert.equal($$(".thread").length, 0)
  act("filter:all")
  act("choose:1:pending")
  assert($('[data-action="review"]').disabled)
  await new Promise(resolve => setImmediate(resolve))
  w.close()
}

async function checkMockLock() {
  const data = {...fixture, reviews: fixture.reviews.map((c, i) =>
    i === 2 ? {...c, mockBlocked: true, basis: "実際の処理で再検証"} : c)}
  const key = "pr-review|preview-v1|" + data.fingerprint
  const items = Object.fromEntries(data.reviews.map(c =>
    [c.id, {category: "MUST", choice: "include", body: "編集済み"}]))
  const saved = {[key]: JSON.stringify({items, finalized: Date.now()})}
  const {w, $, act, set, copied} = open(data, {saved})
  assert.equal($('[data-label="2"]'), null)
  assert.match($('[data-row="2"]').textContent, /要確認.*再検証待ち/)
  assert.equal($('[data-label="1"]').value, "MUST")
  act("jump:2")
  assert.equal($("#comment-2 .badge").textContent, "未判断")
  assert.match($("#comment-2 .evidence").textContent, /実際の処理で再検証/)
  act("edit:2")
  assert.equal($('[data-label="2"]'), null)
  set("textarea", "[MUST] 実際の処理で再現しますか？")
  act("accept:2")
  act("copy:2")
  assert.equal(copied(), "[要確認] 実際の処理で再現しますか？")
  assert.equal(JSON.parse(w.localStorage.getItem(key)).items.c3.category, "CHECK")
  await new Promise(resolve => setImmediate(resolve))
  w.close()
}

function checkUpdatedPreview() {
  const data = {...fixture, storageId: "d".repeat(64),
    reviews: fixture.reviews.map((c, i) => ({...c, revision: String(i).repeat(64)}))}
  const storageKey = "pr-review|preview-v2|" + data.storageId
  const first = open(data)
  first.set('[data-label="0"]', "PROPOSAL")
  first.act("jump:0")
  first.act("edit:0")
  first.set("textarea", "保存した案")
  first.act("accept:0")
  first.act("choose:1:include")
  first.act("choose:2:hold")
  first.act("choose:3:skip")
  first.act("review")
  first.act("finalize")
  const saved = {...first.w.localStorage}
  assert.ok(JSON.parse(saved[storageKey]).finalized)
  first.w.close()

  // Move keys to other positions. A replacement with the same display position
  // and an unchanged text with revised evidence must both start undecided.
  const reorder = (cards) => cards.map((c, i) => ({...c, id: "c" + (i+1), num: i+1}))
  const [a,b,c,e] = data.reviews
  const updated = {...data, fingerprint: "e".repeat(64),
    reviews:reorder([{...b, revision:"a".repeat(64)}, c, a, {...e, key:"chat-3"}])}
  const next = open(updated, {saved})
  assert.equal(next.$('[data-label="2"]').value, "PROPOSAL")
  assert.match(next.$("#statusbar").textContent, /2 件は未判断/)
  next.act("tab:comments")
  assert.deepEqual(next.$$(".thread .badge").map(n=>n.textContent), ["未判断","保留","採用","未判断"])
  assert.match(next.$("#comment-2 .c-body").textContent, /保存した案/)
  assert.doesNotMatch(next.$("#comment-0 .c-body").textContent, /保存した案/)
  const migrated = {...next.w.localStorage}
  assert.equal(Object.keys(migrated).length, 1)
  assert.equal(JSON.parse(migrated[storageKey]).finalized, null)
  next.w.close()

  const rollback = open(data, {saved:migrated})
  rollback.act("tab:comments")
  assert.deepEqual(rollback.$$(".thread .badge").map(n=>n.textContent), ["採用","未判断","保留","未判断"])
  rollback.w.close()
  const removed = open({...data, reviews:[a,b,c]}, {saved})
  assert.equal(JSON.parse(removed.w.localStorage.getItem(storageKey)).finalized, null)
  removed.w.close()
  const other = open({...data, storageId:"f".repeat(64)}, {saved})
  assert(other.$('[data-action="review"]').disabled)
  other.w.close()

  const oldKey = "pr-review|preview-v1|" + fixture.fingerprint
  const oldSaved = {[oldKey]: JSON.stringify({
    items:Object.fromEntries(data.reviews.map(row => [row.id,
      {body:"変更済み", category:"MUST", choice:"include"}])), finalized:123})}
  const old = open(data,{saved:oldSaved})
  assert.equal(JSON.parse(old.w.localStorage.getItem(storageKey)).finalized,123)
  old.w.close()
  const migratedOld = open({...data, fingerprint:"0".repeat(64), legacyFingerprint:data.fingerprint},
    {saved:oldSaved})
  assert.equal(JSON.parse(migratedOld.w.localStorage.getItem(storageKey)).items[a.key].body,"変更済み")
  migratedOld.w.close()
  const different = open({...updated, fingerprint:"1".repeat(64)}, {saved:oldSaved})
  assert(different.$('[data-action="review"]').disabled)
  different.w.close()

  const locked = open({...data, reviews:[{...a,mockBlocked:true,category:"CHECK"},b,c,e]}, {saved})
  locked.act("tab:comments")
  assert.equal(locked.$("#comment-0 .badge").textContent, "未判断")
  assert.equal(locked.$('[data-label="0"]'), null)
  locked.w.close()
  const conflict = open(data, {saved})
  conflict.w.localStorage.setItem(storageKey, migrated[storageKey])
  conflict.set('[data-label="0"]', "NITS")
  assert.equal(conflict.w.localStorage.getItem(storageKey),migrated[storageKey])
  assert.match(conflict.$("#notice").textContent, /別のタブ/)
  conflict.w.close()
  const unavailable = open(data,{mobile:true})
  unavailable.act("jump:0")
  unavailable.act("choose:0:include")
  assert.equal(unavailable.$("#comment-0 .badge").textContent,"採用")
  assert.match(unavailable.$("#statusbar").textContent,/保存領域が使えません/)
  unavailable.w.close()
}

async function checkDiscussion() {
  const thread = "1".repeat(8) + "-" + ("2".repeat(4) + "-").repeat(3) + "3".repeat(12)
  const data = {...fixture,thread,storeHint:"evidence/fixture-1/runs"}
  const {w, $, $$, act, copied, set} = open(data)
  assert.equal($$(".matrix-row .ref-copy").length, 4)
  assert($$(".matrix-row .ref-copy").every(b=>b.textContent.includes("IDをコピー")))
  assert.equal($$(".matrix-row .discuss").length, 3)
  assert.equal($("#discussion").open,false)
  act("copy-id:0")
  assert.equal(copied(),"test/chat-2")
  assert.equal($("#discussion").open,false)
  act("discuss:1")
  assert.equal($("#discussion .ref-copy"),null)
  assert($("#discussion").open)
  assert.equal($("#discussion .discussion-id code").textContent, "test/相談7")
  const fresh = new URL($("#discussion .new-chat").href)
  assert.equal(fresh.protocol,"codex:")
  assert.equal(fresh.hostname,"threads")
  assert.equal(fresh.pathname,"/new")
  assert.deepEqual([...fresh.searchParams.keys()],["prompt"])
  const prompt = fresh.searchParams.get("prompt")
  assert.match(prompt,/pr-review inspect test\/相談7/)
  assert.match(prompt,/PR_REVIEW_RUNS=~\/.local\/share\/pr-review\/evidence\/fixture-1\/runs/)
  for (const unsafeText of [unsafe,file,thread,data.title,"コメント案1","見出し1"]) assert(!prompt.includes(unsafeText))
  act("copy-starter:1")
  assert.equal(copied(),prompt)
  assert.equal($("#discussion .return-chat").href,"codex://threads/"+thread)
  const link = $("#discussion .return-chat")
  link.addEventListener("click", e=>e.preventDefault())
  link.dispatchEvent(new w.MouseEvent("click",{bubbles:true,cancelable:true}))
  assert.equal(copied(),prompt)
  act("dismiss-chat")
  act("jump:1")
  act("edit:1")
  set("textarea",unsafe)
  act("copy-id:1")
  assert.equal(copied(),"test/相談7")
  assert.equal($("#discussion").open,false)
  assert.equal($("textarea").value,unsafe)
  act("discuss:1")
  assert.equal(new URL($("#discussion .new-chat").href).searchParams.get("prompt"),prompt)
  act("dismiss-chat")
  assert.equal($("textarea").value,unsafe)
  act("cancel:1")
  act("tab:files")
  act("copy-id:1")
  assert.equal(copied(),"test/相談7")
  assert.equal($("#discussion").open,false)
  assert.equal($("#comment-1 .badge").textContent,"未判断")
  await new Promise(resolve=>setImmediate(resolve))
  w.close()
  const m = open({...fixture,thread:"bad?prompt=aaa",storeHint:"../../outside"},{mobile:true,hash:"#"+encodeURIComponent("相談7")})
  assert(m.$("#comment-1.current"))
  m.act("discuss:1")
  assert(!m.$("#discussion .return-chat"))
  assert(!m.$(".starter").textContent.includes("PR_REVIEW_RUNS"))
  m.act("dismiss-chat")
  m.w.navigator.clipboard.writeText = async()=>{throw Error("blocked")}
  m.act("copy-id:1")
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(m.$("#discussion").open,false)
  const box = m.$("#comment-1 .manual-id")
  assert(box.readOnly)
  assert.equal(box.value,"test/相談7")
  assert.equal(box.selectionStart,0)
  assert.equal(box.selectionEnd,box.value.length)
  m.act("copy-id:1")
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(m.$$(".manual-id").length,1)
  let legacy
  m.w.document.execCommand = cmd => {
    assert.equal(cmd,"copy")
    legacy = m.$("textarea").value
    return true
  }
  m.act("copy-id:1")
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(legacy,"test/相談7")
  assert.equal(m.$("#discussion").open,false)
  assert.equal(m.$(".manual-id"),null)
  m.w.close()
}

async function main() {
  await checkDiscussion()
  checkUpdatedPreview()
  await checkMockLock()
  await review(fixture, false)
  await review({...fixture, kind: "commit", number: null, viewCount: 9, hasDrafts: false}, true)
  const empty = open({...fixture, reviews: [], files: [], totals: [0, 0], viewCount: 0})
  empty.act("tab:comments")
  empty.act("tab:files")
  assert(empty.$(".empty"))
  empty.w.close()
  const unanchored = open({...fixture, files: [], totals: [0, 0],
    reviews: [{...fixture.reviews[3], id: "__proto__", key: unsafe, label: unsafe, num: 1}]})
  unanchored.act("tab:files")
  assert.equal(unanchored.$(".missing .badge").textContent, "差分の該当行なし")
  unanchored.act("choose:0:include")
  unanchored.act("review")
  assert.match(unanchored.$(".final-entry").textContent, /差分の該当行なし/)
  unanchored.act("finalize")
  unanchored.act("back")
  assert.equal(unanchored.$(".c-head .badge").textContent, "確定済み")
  unanchored.w.close()
  console.log("offline preview UI OK")
}

main().catch(e => { console.error(e); process.exitCode = 1 })
