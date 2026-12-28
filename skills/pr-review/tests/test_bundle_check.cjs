"use strict"

// Synthetic sources only. Neither the build configuration nor the generated
// bundle may run, and even an existing file on disk must not fill a missing slot.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { spawnSync } = require("node:child_process")

const check = path.resolve(__dirname, "../scripts/engine/bundle-check.cjs")
const cwd = fs.mkdtempSync(path.join(os.tmpdir(), "bundle-check-"))
const sideEffect = 'require("node:fs").writeFileSync("ran", "unexpected");'
const issue = {
  kind: "fixed-extension", entry: "apps/worker/main.ts", file: "src/use.ts",
  line: 2, specifier: "@/math", expected: "src/math.ts", resolved: "src/math/index.ts",
  config: "apps/worker/build.js", configLine: 6, chain: ["apps/worker/main.ts", "src/use.ts"],
}
const files = {
  [issue.entry]: 'import "../../src/use"; import "./external";' + sideEffect,
  [issue.file]: 'import "uninstalled";\nexport { read } from "@/math";',
  [issue.resolved]: 'export function read() { return 42 }',
  [issue.config]: sideEffect + ' throw new Error("must not run");',
  "apps/worker/external.ts": "invalid syntax ???",
}

function run(change = {}, overrides = {}) {
  const input = JSON.stringify({ issue: { ...issue, ...change }, files: { ...files, ...overrides } })
  const result = spawnSync(process.execPath, [check], {
    cwd, input, encoding: "utf8", timeout: 8000,
    env: { PATH: process.env.PATH, HOME: cwd, NODE_NO_WARNINGS: "1" },
  })
  assert.equal(result.status, 0, result.error?.message || result.stderr)
  assert.equal(result.stderr, "")
  assert.equal(fs.existsSync(path.join(cwd, "ran")), false)
  assert.ok(!result.stdout.includes("must not run") && !result.stdout.includes("invalid syntax"))
  return JSON.parse(result.stdout)
}

try {
  fs.mkdirSync(path.join(cwd, "src"))
  fs.writeFileSync(path.join(cwd, issue.expected), files[issue.resolved])
  const result = run()
  assert.equal(result.engine, "esbuild-wasm")
  assert.equal(result.version, "0.25.12")
  assert.equal(result.ok, true)
  assert.equal(result.confirmed, true)
  assert.equal(result.fixedFailed, true)
  assert.equal(result.controlPassed, true)
  assert.ok(result.externalized >= 3)

  const chain = [issue.entry, "src/nested/consumer.ts", issue.file]
  const nested = {
    [issue.entry]: 'import "@/nested/consumer";',
    [chain[1]]: 'import "@/use";',
  }
  assert.equal(run({ chain }, nested).confirmed, true)
  assert.equal(run({ chain }, { ...nested, [chain[1]]: 'import "@/other";' }).confirmed, false)
  assert.equal(run({ chain }, { ...nested, [issue.entry]: 'import "@other/nested/consumer";' }).confirmed, false)

  // TypeScript strips both explicit and implicit type-only imports.
  for (const source of [
    'import type { T } from "@/math";',
    'import { T } from "@/math"; type A = T;',
    'if (false) { require("@/math") }',
  ]) {
    const erased = run({}, { [issue.file]: "\n" + source })
    assert.equal(erased.confirmed, false)
    assert.equal(erased.fixedFailed, false)
  }
  const direct = run({ entry: issue.file, chain: [issue.file] }, {
    [issue.file]: 'import type { T } from "@/math";\nexport { read } from "@/math";',
  })
  assert.equal(direct.confirmed, true)
  const unrelated = run({ line: 1 })
  assert.equal(unrelated.fixedFailed, false)
  assert.equal(unrelated.confirmed, false)
  const broken = run({}, { [issue.resolved]: "invalid syntax ???" })
  assert.equal(broken.fixedFailed, true)
  assert.equal(broken.controlPassed, false)
  assert.equal(broken.confirmed, false)

  assert.equal(run({}, { [issue.expected]: files[issue.resolved] }).confirmed, false)
  assert.equal(run({ resolved: "src/missing.ts" }).confirmed, false)
  assert.equal(run({ expected: "src/other.ts" }).confirmed, false)
  assert.equal(run({ chain: [issue.file] }).ok, false)
  assert.equal(run({ kind: "unresolved" }).ok, false)
  assert.equal(run({ resolved: "../outside.ts" }).ok, false)
  assert.equal(run({}, { "/absolute.ts": "ignored" }).ok, false)
  assert.deepEqual(fs.readdirSync(cwd), ["src"])
} finally {
  fs.rmSync(cwd, { recursive: true, force: true })
}
