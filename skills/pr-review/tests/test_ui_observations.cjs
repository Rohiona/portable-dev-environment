"use strict"
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { load } = require("../scripts/engine/ast-try/lib.cjs")
const observe = require("../scripts/engine/parts/ui-observations.cjs")

function probe(files, edits) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ui-case-"))
  const previous = process.env.DIRS
  try {
    process.env.DIRS = "src"
    const changes = []
    for (const [file, text] of Object.entries(files)) {
      const target = path.resolve(dir, "src", file)
      assert(target.startsWith(dir + path.sep))
      fs.mkdirSync(path.dirname(target), { recursive: true })
      fs.writeFileSync(target, text)
      if (!edits[file]) continue
      changes.push("===== src/" + file, "…", "     - removed")
      text.split("\n").forEach((line, i) => {
        const added = edits[file] === true || edits[file].includes(i + 1)
        changes.push(String(i + 1).padStart(4) + (added ? " + " : "   ") + line)
      })
    }
    const questions = observe(load(dir), changes.join("\n"))
    for (const q of questions) {
      assert.equal(q.kind, "画面")
      assert(q.title && q.fact && q.ask && q.sites.length)
      assert.doesNotMatch(JSON.stringify(q), /DO_NOT_ECHO|PrivateLabel|\brouter\b/)
      for (const ref of [...q.sites.map((s) => s.ref), ...q.peers]) {
        const [, file, line] = /^repo\/src\/(.+):(\d+)$/.exec(ref)
        assert(files[file]?.split("\n")[+line - 1]?.trim(), ref)
        assert(q.fact.includes(ref), ref)
      }
    }
    return questions
  } finally {
    if (previous === undefined) delete process.env.DIRS
    else process.env.DIRS = previous
    fs.rmSync(dir, { recursive: true, force: true })
  }
}

const view = `import * as m from "./labels"
import { Card as Item } from "./card"
export const Screen: FC = () => (
  <Shell>
    <PageTitle><PageTitle.Title>{m.PrivateLabel()}</PageTitle.Title></PageTitle>
    <main><Item /></main>
  </Shell>
)`
const card = `import { PrivateLabel as title } from "./labels"
export const Card: React.FC = () => {
  return <section>
    <h2>{title()}</h2>
  </section>
}`
const files = {
  "screen.tsx": view,
  "card.tsx": card,
  "labels.ts": 'export const PrivateLabel = () => "DO_NOT_ECHO"',
}
const single = { "screen.tsx": [5] }
const q = probe(files, single)
assert.equal(q.length, 1)
assert.deepEqual(q[0].sites, [{ ref: "repo/src/screen.tsx:5" }])
assert.deepEqual(q[0].peers, ["repo/src/screen.tsx:6", "repo/src/card.tsx:4"])
assert.match(q[0].ask, /見出し/)
assert.deepEqual(probe(files, { "screen.tsx": [6] }), [])
assert.deepEqual(probe(files, { "screen.tsx": [] }), [])

// One shared heading, including a second page shell and a missing generated module.
const shells = probe(
  {
    "screen.tsx": view,
    "other.tsx": view
      .replace("{ Card as Item }", "{ Card as Panel }")
      .replace("<Item />", "<Panel /><Panel />"),
    "card.tsx": card,
  },
  { ...single, "other.tsx": true, "card.tsx": true },
)
assert.equal(shells.length, 1)
assert.deepEqual(shells[0].sites.map((s) => s.ref).sort(), [
  "repo/src/other.tsx:5",
  "repo/src/screen.tsx:5",
])
const multiline = probe(
  {
    "screen.tsx": view
      .replace("* as m", "{ catalog as m }")
      .replace("{m.PrivateLabel()}", "{\n m.PrivateLabel()\n}"),
    "card.tsx": card
      .replace("PrivateLabel as title", "catalog")
      .replace("{title()}", "\n {catalog.PrivateLabel()}\n"),
  },
  { "screen.tsx": [6] },
)
assert.equal(multiline.length, 1)
assert.deepEqual(multiline[0].sites, [{ ref: "repo/src/screen.tsx:6" }])
assert(multiline[0].peers.includes("repo/src/card.tsx:5"))
assert.deepEqual(
  probe(
    {
      "screen.tsx": view,
      "card.tsx": card.replace("./labels", "./different"),
    },
    single,
  ),
  [],
)

function pair(child, parent = "<><h1>DO_NOT_ECHO</h1><Body /></>") {
  return probe(
    {
      "screen.tsx":
        'import Body from "./child"\nexport default function Page() { return (' + parent + ") }",
      "child.tsx": child,
    },
    { "screen.tsx": true },
  )
}
const fn = 'export default function Panel(){ return <h2>{"DO_NOT_ECHO"}</h2> }'
assert.equal(pair(fn).length, 1)
assert.equal(pair("const Panel:FC=()=> <h2>DO_NOT_ECHO</h2>\nexport default Panel").length, 1)
assert.equal(pair("export default () => <h2>DO_NOT_ECHO</h2>").length, 1)
for (const body of [
  "<button>DO_NOT_ECHO</button>",
  "<td>DO_NOT_ECHO</td>",
  "<h2>other</h2>",
  "<h2>DO_NOT_ECHO{extra}</h2>",
  "<div hidden><h2>DO_NOT_ECHO</h2></div>",
  '<h2 className="sr-only">DO_NOT_ECHO</h2>',
])
  assert.deepEqual(pair("export default () => " + body), [])
for (const page of [
  "<><Body /><h1>DO_NOT_ECHO</h1></>",
  "<><button>DO_NOT_ECHO</button><Body/></>",
  "<>{flag ? <h1>DO_NOT_ECHO</h1> : <Body/>}</>",
  "<><h1>DO_NOT_ECHO</h1><Layout fallback={<Body/>}/></>",
  "<><h1>DO_NOT_ECHO</h1><TableCell><Body /></TableCell></>",
])
  assert.deepEqual(pair(fn, page), [])
assert.deepEqual(
  probe(
    {
      ...files,
      "card.tsx": card.replace("./labels", "./elsewhere"),
      "elsewhere.ts": files["labels.ts"],
    },
    single,
  ),
  [],
)
assert.deepEqual(
  probe(
    {
      ...files,
      "card.tsx": card.replace("title()", 'title("other")'),
    },
    single,
  ),
  [],
)
assert.deepEqual(
  probe(
    {
      "screen.tsx": view.replace("./card", "./tests/card"),
      "tests/card.tsx": card.replace("./labels", "../labels"),
    },
    single,
  ),
  [],
)
assert.deepEqual(
  probe(
    {
      ...files,
      "screen.tsx": view.replace("import { Card as Item }", "import { Other as Item }"),
      "card.tsx": card + "\nexport const Other = () => <div/>",
    },
    single,
  ),
  [],
)

const action = `const WAIT = 1_500
export function submit() {
  enqueueSnackbar("DO_NOT_ECHO", {variant: "success"})
  setTimeout(() => {
    void router.push("/DO_NOT_ECHO")
  }, WAIT)
}`
const timers = (text, lines = true, file = "action.tsx") => probe({ [file]: text }, { [file]: lines })
const wait = timers(action, [6])
assert.equal(wait.length, 1)
assert.deepEqual(wait[0].sites, [{ ref: "repo/src/action.tsx:6" }])
assert.deepEqual(wait[0].peers, [
  "repo/src/action.tsx:3",
  "repo/src/action.tsx:4",
  "repo/src/action.tsx:1",
  "repo/src/action.tsx:5",
])
assert.match(wait[0].fact, /1500 ミリ秒/)
assert.match(wait[0].ask, /必要.*操作/)
assert.equal(
  timers(
    'function save(){ toast.success("DO_NOT_ECHO"); window.setTimeout(() => router.replace("/"), 800) }',
  ).length,
  1,
)
assert.equal(
  timers(
    'save({ onSuccess: () => { showSnackbar("DO_NOT_ECHO"); setTimeout(() => router.push("/"), 1000) } })',
  ).length,
  1,
)
const optional = `async function save() {
  await write()
  snackbar.current?.open({
    title: messages.SavedSuccessfully()
  })
  setTimeout(() => { router.replace("/DO_NOT_ECHO") }, 1200)
}`
const conditional = timers(optional)
assert.equal(conditional.length, 1)
assert.match(conditional[0].fact, /参照先がある場合のみ/)
assert.doesNotMatch(conditional[0].fact, /SavedSuccessfully/)
assert.deepEqual(conditional[0].peers, ["repo/src/action.tsx:3", "repo/src/action.tsx:4"])
assert.equal(
  timers(
    optional
      .replace("snackbar.current?.open", "toastRef?.current?.show")
      .replace("SavedSuccessfully", "WriteSucceeded"),
  ).length,
  1,
)
for (const code of [
  optional.replace("SavedSuccessfully", "FailedToSave"),
  optional.replace("SavedSuccessfully", "WriteError"),
  optional.replace("SavedSuccessfully", "SaveUnsuccessful"),
  optional.replace("SavedSuccessfully", "Processing"),
  optional.replace("title:", 'severity: "error", title:'),
  optional.replace("router.replace", "router?.replace"),
  "declare function go(): void; function f(){return} const x = () => {}",
  'function f(){ toast.success("ok"); setTimeout(() => {}, 1000) }',
  'function f(){ toast.success("ok"); setTimeout(() => { return }, 1000) }',
  action.replace("success", "error"),
  action.replace("enqueueSnackbar", "log"),
  action.replace("router.push", "items.push"),
  action.replace("router.push", "router.refresh"),
  action.replace("1_500", "0"),
  action.replace("1_500", "runtime()"),
  action.replace("const WAIT", "let WAIT"),
  action.replace("void router", "if (ready) router"),
  action.replace("setTimeout", "job.setTimeout"),
  action.replace("enqueueSnackbar", "if (ready) enqueueSnackbar"),
  action.replace("setTimeout", "return; setTimeout"),
  'function act(){ setTimeout(() => router.push("/"), 1000); toast.success("ok") }',
  'function act(){ toast.success("ok"); setTimeout(() => other(() => router.push("/")), 1000) }',
  'function act(setTimeout){ toast.success("ok"); setTimeout(() => router.push("/"), 1000) }',
])
  assert.deepEqual(timers(code), [])
assert.deepEqual(timers(action, [2]), [])
assert.deepEqual(timers(action, true, "action.spec.tsx"), [])
console.log("OK")
