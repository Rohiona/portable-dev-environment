"use strict"

const assert = require("node:assert/strict")
const { probeFiles } = require("./observation-fixture.cjs")
const observe = require("../scripts/engine/parts/retry-observations.cjs")
const probe = (source, lines, name = "watch.ts") => probeFiles(observe, { [name]: source }, lines)

const sample = `Promise.all([connect(), settings]).then(([pull, conf]) => {
  let busy = false
  const poll = () => {
    if (!busy && conf.enabled) {
      busy = true
      pull(conf.input)
        .then(send)
        .catch(e => console.warn("DO_NOT_ECHO", e))
        .finally(() => {
          busy = false
        })
    }
    token = requestAnimationFrame(poll)
  }
  token = requestAnimationFrame(poll)
})`

const [q] = probe(sample, [8])
assert.equal(q.kind, "失敗後の再利用")
assert.deepEqual(q.sites, [{ ref: "repo/src/watch.ts:8" }])
for (const i of [1, 4, 6, 10, 13]) assert(q.peers.includes("repo/src/watch.ts:" + i))
assert.match(q.ask, /再初期化/)
assert.match(q.fact, /finally/)
assert.doesNotMatch(JSON.stringify(q), /DO_NOT_ECHO/)
for (const i of [1, 4, 5, 6, 10, 13]) assert.equal(probe(sample, [i]).length, 1, "line " + i)
assert.equal(probe(sample).length, 1)
assert.deepEqual(probe(sample, [7, 15]), [])
assert.deepEqual(probe(sample, null, "loop.test.ts"), [])

for (const changed of [
  sample.replace('console.warn("DO_NOT_ECHO", e)', 'stop()'),
  sample.replace('console.warn("DO_NOT_ECHO", e)', '{ console.warn(e); reset() }'),
  sample.replace('console.warn("DO_NOT_ECHO", e)', 'console.warn(reset())'),
  sample.replace("busy = false\n        }", "busy = true\n        }"),
  sample.replace("busy = false\n        }", "let busy = false\n        }"),
  sample.replace("busy = false\n        }", "busy = false; stop()\n        }"),
  sample.replace("!busy", "!different"),
  sample.replace("busy = true", "busy = false"),
  sample.replace("requestAnimationFrame(poll)", "requestAnimationFrame(other)"),
  sample.replace("token = requestAnimationFrame(poll)", "return; requestAnimationFrame(poll)"),
  sample.replace("const poll = ()", "const poll = (pull)"),
  sample.replace("const poll = ()", "const poll = (requestAnimationFrame)"),
  sample.replace("busy = true", "const pull = connect(); busy = true"),
  sample.replace(".then(send)", ".then(send, reset)"),
]) assert.deepEqual(probe(changed), [], changed)

const simple = `async function open() {
  const channel = await start()
  function repeat() {
    channel.read().catch(error => console.error(error))
    setTimeout(repeat, 10)
  }
  repeat()
}`
assert.equal(probe(simple).length, 1)
assert.deepEqual(probe(simple.replace("const channel", "let channel")), [])
assert.deepEqual(probe(simple.replace("channel.read()", "fetch(url)")), [])

const empty = sample.replace('e => console.warn("DO_NOT_ECHO", e)', '() => {}')
assert.equal(probe(empty).length, 1)
for (const changed of [
  sample.replace("const poll = ()", "const poll = (console)"),
  sample.replace("const poll = () => {", "const poll = () => { let busy = false"),
  sample.replace("const poll = () => {", "const poll = () => { let pull = init()"),
  sample.replace("busy = false\n        }", "busy = false; channel.dispose()\n        }"),
  sample.replace("requestAnimationFrame(poll)", "setTimeout(other, 1)"),
  sample.replace("!busy &&", "busy &&"),
  sample.replace("!busy &&", "!busy ||"),
]) assert.deepEqual(probe(changed), [], changed)
