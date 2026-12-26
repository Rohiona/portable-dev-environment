"use strict"
const assert = require("node:assert/strict")
const extract = require("../scripts/engine/parts/firestore.cjs")

// Simulate the filtered snapshot and prepare.numbered() entirely in memory.
function packet(name, code, changed) {
  const rows = code
    .split("\n")
    .map((s, i) => String(i + 1).padStart(4) + (changed && !changed.includes(i + 1) ? "   " : " + ") + s)
  return ["===== " + name, "…", ...rows].join("\n")
}
function inspect(
  files,
  changes = {},
  diff = Object.entries(files)
    .map(([f, code]) => packet(f, code, changes[f]))
    .join("\n"),
) {
  const result = extract("repo", diff, {
    lstatSync(path) {
      const name = path.slice(5)
      if (name === "link" || name === "alias.ts") return { isFile: () => false, isDirectory: () => false }
      if (name.startsWith("link/")) assert.fail("followed symlink")
      if (name === "deleted.ts") return undefined
      return { isFile: () => Object.hasOwn(files, name), isDirectory: () => !Object.hasOwn(files, name) }
    },
    readFileSync(path) {
      const data = files[path.slice(5)]
      assert.equal(typeof data, "string", "unexpected read of " + path)
      return data
    },
  })
  assert.deepEqual(result.notes, [])
  for (const q of result.questions) {
    assert.equal(q.kind, "Firestore")
    assert.ok(q.ask && q.title && q.sites.length)
    for (const s of q.sites) assert.ok(q.fact.includes(s.ref))
  }
  assert.doesNotMatch(JSON.stringify(result), /SENTINEL/)
  return result
}
const scan = (...args) => inspect(...args).questions
const ops = (q) => q.sites.map((s) => s.operation)
const refs = (q) => q.sites.map((s) => s.ref)

const tx = `import { runTransaction as run } from "firebase/firestore"
run(client, async (tx) => {
  const snap = await tx.get(ref)
  await sendSENTINEL("SENTINEL")
  tx.set(ref, { key: snap }, { merge: true })
  { const tx = new Map(); tx.set("SENTINEL", 5) }
  function deferred() { fetch("SENTINEL") }
})
const untouched = 1`
const file = "src/sub dir/handler.ts"
const [transaction, set] = scan({ [file]: tx }, { [file]: [4, 5] })
assert.deepEqual(ops(transaction), ["runTransaction", "get", "send…", "set"])
assert.deepEqual(
  refs(transaction),
  [2, 3, 4, 5].map((i) => `repo/${file}:${i}`),
)
assert.deepEqual(ops(set), ["set（マージ）"])
assert.deepEqual(scan({ [file]: tx }, { [file]: [9] }), [])

const batch = `import * as sdk from 'firebase/firestore'
const a = sdk.writeBatch(db)
const b = sdk.writeBatch(db)
a.set(one, data)
b.update(two, change)
const alias = a
await alias.commit()
await b.commit()`
const [write, replace] = scan({ "x.tsx": batch }, { "x.tsx": [4] })
assert.deepEqual(refs(write), ["repo/x.tsx:2", "repo/x.tsx:4", "repo/x.tsx:7"])
assert.deepEqual(ops(write), ["バッチ作成", "set", "commit"])
assert.deepEqual(ops(replace), ["set（全体を置換）"])
const removed = "const batch = database.batch()\nbatch.update(doc, obj)"
const deletion = packet("x.ts", removed, []) + "\n     - await batch.commit()"
const [after] = scan({ "x.ts": removed }, {}, deletion)
assert.deepEqual(ops(after), ["バッチ作成", "update"])
const committed = removed + "\nawait batch.commit()"
const unrelated = packet("x.ts", committed, []) + "\n     - const old = 42\n   4 + const next = 1"
assert.deepEqual(scan({ "x.ts": committed + "\nconst next = 1" }, {}, unrelated), [])

const [retry, bulk, sets] = scan({
  "a.mts": `import { getFirestore as create } from 'firebase-admin/firestore'
const store = create()
const doc = store.collection("SENTINEL").doc()
doc.set(data, { mergeFields: ["SENTINEL"] })
function save(t) { t.update(doc, data); return t.getAll(doc) }
store.runTransaction(save)
db.runTransaction(save)`,
  "b.cts": `import { Firestore as Store } from '@google-cloud/firestore'
const main = new Store()
main.batch()
  .set(ref, data, {merge: false})
  .commit()
main.doc("SENTINEL").set(data, { ...flags })`,
  "c.ts": `import { setDoc as save } from 'firebase/firestore'
save(doc, data, opts)
firestore.runTransaction(async t => { await t.get(ref); t.delete(ref) })`,
})
assert.deepEqual(ops(retry), [
  "runTransaction",
  "runTransaction",
  "コールバック",
  "update",
  "getAll",
  "runTransaction",
  "get",
  "delete",
])
assert.deepEqual(ops(bulk), ["バッチ作成", "set", "commit"])
assert.deepEqual(refs(bulk), ["repo/b.cts:3", "repo/b.cts:4", "repo/b.cts:5"])
assert.deepEqual(ops(sets), [
  "set（mergeFields 指定）",
  "set（全体を置換）",
  "set（マージの有無は未判定）",
  "setDoc（マージの有無は未判定）",
])

const ignored = [
  "tests/api.ts",
  "src/__tests__/foo.ts",
  "__mocks__/store.ts",
  "tools/mock.ts",
  "a.spec.tsx",
  "b.test.ts",
  "c.mock.mts",
  "src/mockDb.ts",
  "src/fakeStore.ts",
  "FakeClient.ts",
  "src/fakes/foo.ts",
  "src/handler.fake.ts",
  "docs/a.ts",
  "README.md",
  "doc.js",
  "x.d.ts",
  "link/f.ts",
  "alias.ts",
  "deleted.ts",
  "../a.ts",
  "/a.ts",
  "a/../b.ts",
  "a\\b.ts",
]
assert.deepEqual(
  scan(
    Object.fromEntries(ignored.map((f) => [f, null])),
    {},
    ignored.map((f) => packet(f, "db.batch()")).join("\n"),
  ),
  [],
)
assert.deepEqual(
  scan({
    "other.ts": `import { writeBatch, runTransaction, setDoc } from './not-an-sdk'
throw new Error("SENTINEL")
// db.runTransaction(async t => t.set(ref, data))
const str = "database.batch().commit()"
const db = new Map(); db.set(1, 2)
const b = writeBatch(db); b.set(doc, data); b.commit()
remote.runTransaction(t => t.update(doc, data))
runTransaction(db, tx => tx.delete(doc))
setDoc(doc, data)`,
  }),
  [],
)

const factory = `import type { Firestore as Store } from "@google-cloud/firestore"
const COLLECTION = 'job-runs' as const
interface Job { readonly id: string; state: string; attempts: number }
function createStore(databaseOf: (org: OrgId) => Store) {
  return { write: async (org: OrgId, record: Job) => {
    await databaseOf(org)
      .collection(COLLECTION)
      .doc(record.id)
      .set(record)
  }}
}`
const saved = inspect({ "store.ts": factory })
assert.deepEqual(saved.stores, [
  { ref: "repo/store.ts:9", collection: "job-runs", fields: ["id", "state", "attempts"], idField: "id" },
])
assert.equal(saved.questions.length, 1)
assert.deepEqual(refs(saved.questions[0]), ["repo/store.ts:9"])
assert.deepEqual(ops(saved.questions[0]), ["set（全体を置換）"])
const untyped = factory.replace("record: Job", "record")
assert.deepEqual(inspect({ "store.ts": untyped }).stores, [{ ...saved.stores[0], fields: [] }])
const edited = inspect({ "store.ts": factory }, { "store.ts": [9] })
assert.deepEqual(edited.stores, [])
assert.deepEqual(edited.questions, saved.questions)

const typed = `import type * as admin from "firebase-admin/firestore"
function forTenant(id: string): admin.Firestore { return lookup(id) }
const payload = { state, attempts: 2, detail: "SENTINEL" } as const
forTenant(org).collection("tasks").doc(key).create(payload)
class Store {
  constructor(private databaseOf: (id: string) => admin.Firestore) {}
  write(record: { key: string; ok: boolean }) {
    return this.databaseOf(org).collection("runs").doc(record.key).set(record, { merge: true })
  }
}
const databaseOf = (org: string): admin.Firestore => lookup(org)
databaseOf(org).collection("audit").doc("SENTINEL").create({ ...payload })
databaseOf(org).collection("events").doc().create({ ok: true })
type Event = { source: string; time: number }
function save(row: Event) { return forTenant(org).collection("logs").doc(row.source).create(row) }`
const typedResult = inspect({ "typed.ts": typed })
assert.deepEqual(typedResult.stores, [
  { ref: "repo/typed.ts:4", collection: "tasks", fields: ["state", "attempts", "detail"], idField: "key" },
  { ref: "repo/typed.ts:8", collection: "runs", fields: ["key", "ok"], idField: "key" },
  { ref: "repo/typed.ts:12", collection: "audit", fields: [], idField: "" },
  { ref: "repo/typed.ts:13", collection: "events", fields: ["ok"], idField: "" },
  { ref: "repo/typed.ts:15", collection: "logs", fields: ["source", "time"], idField: "source" },
])
assert.deepEqual(ops(typedResult.questions[0]), ["set（マージ）"])

const start = `import { getFirestore } from "firebase-admin/firestore"
const client = getFirestore()`
const one = 'client.collection("jobs").doc(record.id).set(record)'
const duplicate = inspect({ "a.ts": [start, one + "; " + one, one].join("\n") })
assert.deepEqual(
  duplicate.stores.map((s) => s.ref),
  ["repo/a.ts:3", "repo/a.ts:4"],
)
const mixed = one + '; client.collection("jobs").doc(other.key).create({ status: "SENTINEL" })'
assert.deepEqual(inspect({ "a.ts": [start, mixed].join("\n") }).stores, [
  { ref: "repo/a.ts:3", collection: "jobs", fields: [], idField: "" },
])
assert.deepEqual(inspect({ "a.ts": [start, one, one].join("\n") }, { "a.ts": [4] }).stores, [])
const modified = [start, one].join("\n")
const replaced = packet("a.ts", modified, [3]).replace(
  "   3 + ",
  "     - client.collection('jobs').doc(k).set(old)\n   3 + ",
)
assert.deepEqual(inspect({ "a.ts": modified }, {}, replaced).stores, [])

const unsupported = inspect({
  "fake.ts": factory,
  "tests/store.ts": factory,
  "unrelated.ts": `import type { Firestore } from "./other"
function databaseOf(org): Firestore { return other(org) }
databaseOf(org).collection("jobs").doc(key).set(data)
const text = "client.collection('SENTINEL').doc(key).create(data)"
// client.collection('SENTINEL').doc(key).set(data)`,
  "async.ts": `import type { Firestore } from '@google-cloud/firestore'
declare function lookup(id): Promise<Firestore>
lookup(org).collection("jobs").doc(key).set(data)
function write(databaseOf: (org: string) => Other) {
  return databaseOf(org).collection("jobs").doc(key).set(data)
}`,
})
assert.deepEqual(unsupported.questions, [])
assert.deepEqual(unsupported.stores, [])
assert.deepEqual(
  inspect({
    "unsupported.ts":
      start +
      `
client.collection("jobs/" + org).doc(key).set(data)
client.collection("SENTINEL/path").doc(key).create(data)
client.collection("sk-SENTINEL").doc(key).set(data)
client.collection("jobs").doc(key).update(data)
client.collection("jobs").doc(key).delete()
client.collection("SENTINEL").doc(...ids).set(data)
client.collection("SENTINEL").doc(key).create(data, other)
let collection = "SENTINEL"
client.collection(collection).doc(key).create(data)
const ref = client.collection("SENTINEL").doc(key)
ref.set(data)
db.collection("SENTINEL").doc(key).set(data)
`,
  }).stores,
  [],
)
console.log("OK")
