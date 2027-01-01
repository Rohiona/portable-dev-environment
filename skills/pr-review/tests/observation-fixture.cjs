"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { load } = require("../scripts/engine/ast-try/lib.cjs")

// A separate temporary project keeps imports, shadowed declarations and
// edited-line membership realistic without loading any application modules.
function probeFiles(observe, files, changes, warnings) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "observation-"))
  const saved = process.env.DIRS
  try {
    process.env.DIRS = "src"
    fs.mkdirSync(path.join(dir, "src"))
    const diff = []
    for (const [file, body] of Object.entries(files)) {
      fs.writeFileSync(path.join(dir, "src", file), body)
      diff.push("===== src/" + file)
      body.split("\n").forEach((s, i) => {
        const edited = !changes || (Array.isArray(changes) ? changes : changes[file])?.includes(i + 1)
        diff.push(String(i + 1).padStart(4) + (edited ? " + " : "   ") + s)
      })
    }
    const alerts = warnings ?? []
    const questions = observe(load(dir), diff.join("\n"), { warnings: alerts })
    if (!warnings) assert.deepEqual(alerts, [])
    for (const q of questions) {
      assert(q.kind && q.title && q.ask && q.fact && q.sites.length)
      const refs = q.sites.map(s => s.ref).concat(q.peers)
      assert.equal(new Set(refs).size, refs.length)
      for (const ref of refs) {
        const [, name, line] = /^repo\/src\/(.+):(\d+)$/.exec(ref)
        assert(files[name].split("\n")[Number(line) - 1]?.trim(), ref)
        assert(hasRef(q, ref), q.fact + " missing " + ref)
      }
    }
    return questions
  } finally {
    if (saved === undefined) delete process.env.DIRS
    else process.env.DIRS = saved
    fs.rmSync(dir, { recursive: true, force: true })
  }
}

function hasRef(q, ref) {
  const parts = q.fact.split(/(repo\/src\/[\w.-]+):/)
  for (let i = 1; i < parts.length; i += 2) {
    const lines = parts[i + 1].match(/^\d+|(?<=L)\d+/g) || []
    if (lines.some(line => parts[i] + ":" + line === ref)) return true
  }
  return false
}
module.exports = { probeFiles, hasRef }
