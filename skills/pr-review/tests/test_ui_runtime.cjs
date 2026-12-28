"use strict"

const assert = require("node:assert/strict")
const { spawnSync } = require("node:child_process")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const tool = path.resolve(__dirname, "../scripts/engine/ui-runtime.cjs")
const { loadRuntime } = require(tool)

function verify(version) {
  const { sources, versions } = loadRuntime(version)
  assert.deepEqual(versions, { react: version, "react-dom": version })
  for (const name of Object.keys(versions)) {
    assert.ok(sources[name].includes("var ReactVersion = '" + version + "'"))
  }
}

verify("18.3.1")
for (const version of [undefined, null, ["18.3.1"], "__proto__", "../react", "18.3.0", "19.0.0"]) {
  assert.throws(() => loadRuntime(version), /未対応/)
}

// A matching manifest alone does not establish the runtime being executed.
const read = fs.readFileSync
try {
  fs.readFileSync = function (file, ...args) {
    const bytes = read.call(this, file, ...args)
    if (file.endsWith("react-dom.development.js")) bytes[0] ^= 1
    return bytes
  }
  assert.throws(() => loadRuntime("18.3.1"), /react-dom 18\.3\.1.*不一致/)
} finally {
  fs.readFileSync = read
}

// A new machine can run the entire suite without the optional tarballs.
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ui-cache-test-"))
const home = os.homedir
try {
  os.homedir = () => tmp
  assert.throws(() => loadRuntime("18.2.0"), /react 18\.2\.0.*不足/)
  verify("18.3.1")
  const checked = spawnSync(process.execPath, [tool], {
    env: { HOME: tmp, USERPROFILE: tmp, PATH: "" }, encoding: "utf8", timeout: 8000,
  })
  assert.equal(checked.status, 1)
  assert.match(checked.stderr, /18\.2\.0/)
  assert.deepEqual(fs.readdirSync(tmp), [])
  // Simulate corrupted cache content at the expected content address.
  const stat = fs.lstatSync
  try {
    fs.lstatSync = () => ({ size: 1, isFile: () => true })
    fs.readFileSync = () => Buffer.from("x")
    assert.throws(() => loadRuntime("18.2.0"), /18\.2\.0.*不一致/)
  } finally {
    fs.lstatSync = stat
    fs.readFileSync = read
  }
} finally {
  os.homedir = home
  fs.rmSync(tmp, { recursive: true, force: true })
}
