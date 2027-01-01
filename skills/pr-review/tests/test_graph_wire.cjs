"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { scan } = require("../scripts/engine/impact/wire-contracts.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "wire-"))
const files = []
function put(file, content, changed = false) {
  const dest = path.join(root, "repo", file)
  fs.mkdirSync(path.dirname(dest), { recursive: true })
  fs.writeFileSync(dest, content)
  if (changed) files.push({ path: file, repo: changed === true ? content.split("\n").map((_, i) => i + 1) : changed })
}
try {
  put("client.ts", `import { httpsCallable as connect } from "firebase/functions"
function init(route: string) {
  return async (p: unknown) => {
    const send = connect(app, route)
    return await send(p).then(r => r.data)
  }
}
function build(code: string) {
  const send = init("processBatch")
  return async (payload: {color: string; size: number}) => send({code, payload})
}
export const buy = build("reserve")
export const unlisted = build("unknown")
export const direct = connect(app, "single")
export const duplicate = connect(app, "duplicate")`)
  put("dispatcher.ts", `import { onCall as publish } from "firebase-functions/v2/https"
import { dispatch as target } from "./handler"
const table = {reserve: target}
export const processBatch = publish({}, async r => {
  const action = table[r.data.code]
  return action(r, r.data.payload)
})
export const single = publish(req => {
  if (!req.auth) throw Error()
  if (other.data.id) return
  fetch(req.data.id)
  fetch(other.data.id)
  fetch(req.data.id.path)
  fetch(String(req.data.id))
  { const fetch = pretend; fetch(req.data.id) }
  { const req = other; fetch(req.data.id) }
  { let addr = req.data.id; addr = other; fetch(addr) }
  return save(req.data.id)
})
export const duplicate = publish(req => req.data)`)
  put("handler.ts", `const adapt = (cb) => (message, content) => cb({...message, data: content})
export const dispatch = adapt(async req => {
  const {size: count} = req.data
  if (count < 1) return
  const {color: address} = req.data
  const send = fetch
  send(address)
  switch (req.data.color) {
    case "blue": if (req.data.color) fetch(req.data.size)
  }
  return store(req.data)
})`)
  put("other.ts", `import * as http from "firebase-functions/v2/https"
export const duplicate = http.onCall(req => req.data)
export function unknown(p) { return p }`)
  put("order.ts", `import { buy as reserve, direct, duplicate, unlisted } from "./client"
async function order(size: number) {
  if (size <= 0) return
  const result = await reserve({color: "red", size})
  const {meta: details} = result
  const unsafe = details as any
  const id = unsafe?.part["id"]
  const unrelated = (other as any).part.id
  const typed = result.meta.part.id
  {const result = other; (result as any).part}
  const post = direct
  const x = await post({id})
  const bad = (x.data as any)?.status
  duplicate({id})
  unlisted({color: "red", size})
}`, true)
  put("delivery.js", `const post = (body) => fetch("/send", {method:"POST", body: JSON.stringify(body)})
export function send(value) {
  if (value) return post({value})
}
fetch("/remote",{method:"POST",body:JSON.stringify({token:1})})
fetch("/send",{method:"POST",body:JSON.stringify({unchanged:1})})`, [3, 5])
  put("app/send/route.ts", `export async function POST(request) {
  const input = await request.json()
  if (typeof input.value !== 'number') return
  return persist(input)
}`)
  put("decoy.ts", `import {httpsCallable} from "different-package"
import type {httpsCallable as nonValue} from "firebase/functions"
const missing = nonValue(app, "single")
missing({id:1})
const client = httpsCallable(app, "single")
client({id:1})
function fake(fetch, JSON) {
  fetch("/send",{method:"POST",body:JSON.stringify({value:1})})
}
const f = x => x
const a = x => a(x)
a({id:1})
f({id:2})
import {direct} from "./client"
direct({...opts, id:1})
let mutable = direct
mutable({id:2})`, true)

  const rows = scan(context({ root, files }, "repo"))
  assert.deepEqual(rows.map(r => r.name), ["reserve", "post", "duplicate", "unlisted", "post", "fetch"])
  const [r, d, duplicate, unknown, post, remote] = rows
  assert.equal(r.route, "reserve")
  assert.equal(r.endpoint, "processBatch")
  assert.equal(r.wrapper.file, "client.ts")
  assert.equal(r.receiver.file, "handler.ts")
  assert.match(r.owner, /^order\.ts@\d+$/)
  assert.deepEqual(r.fields.map(f => f.name), ["color", "size"])
  assert.equal(r.fields[1].guards[0].text, "!(size <= 0)")
  assert.equal(r.fields[1].type, "number")
  assert.deepEqual(r.unchecked, [])
  assert.deepEqual(r.constraints.map(c => [c.kind, c.field]), [
    ["type", "color"], ["type", "size"], ["guard", "size"], ["guard", "color"],
  ])
  assert.deepEqual(r.escapes.map(e => e.path), ["meta.part.id"])
  assert.equal(r.escapes[0].cast.line, 6)
  assert.equal(d.wrapper.file, "client.ts")
  assert.equal(d.receiver.file, "dispatcher.ts")
  assert.deepEqual(d.unchecked, ["id"])
  assert.deepEqual(d.uses.map(u => [u.field, u.site.line, u.kind]), [["id", 11, "fetch-target"]])
  assert.deepEqual(r.uses.map(u => [u.field, u.site.line, u.kind]), [["color", 7, "fetch-target"]])
  assert.deepEqual(d.escapes.map(e => e.path), ["data.status"])
  for (const item of [duplicate, unknown, remote]) assert.equal(item.receiver, null)
  assert.equal(post.transport, "fetch")
  assert.equal(post.route, "/send")
  assert.equal(post.receiver.file, "app/send/route.ts")
  assert.deepEqual(post.unchecked, [])
  assert.equal(post.fields[0].guards[0].text, "value")
  assert.equal(remote.wrapper, null)
  assert.deepEqual(remote.unchecked, ["token"])
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
