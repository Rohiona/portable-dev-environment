"use strict"

// Runtime names, archive digests and UMD bodies belong to the tool. The PR
// supplies only the version to match. No application package is loaded in Node.
const { createHash } = require("node:crypto")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { gunzipSync } = require("node:zlib")
const { check } = require("./probe.cjs")

const installed = "18.3.1"
const optional = "18.2.0"
const bodies = {
  [installed]: {
    react: "28348fef6cb0ed8b2ceeb22deaf824428fd13875d84c73d38f77dd216fc24e7f",
    "react-dom": "f9044a5e9c39db8bb1a204dff924e526ec0a621e695bb69de1035811be8709e4",
  },
  [optional]: {
    react: "857364e2b982318417025fb9b4b8355c09f75fa46ba0be93f520f769f6757a78",
    "react-dom": "6d11da926dde155c0d8773ae0e05bb64683f1f40d4e1eb628717dd8499172282",
  },
}
const integrity = {
  react: "/3IjMdb2L9QbBdWiW5e3P2/npwMBaU9mHCSCUzNln0ZCYbcfTsGbTJrU/kGemdH2IWmB2ioZ+zkxtmq6g09fGQ==",
  "react-dom": "6IMTriUmvsjHUjNtEDudZfuDQUoWXVxKHhlEGSk81n4YFS+r/Kl99wXiwlVXtPBtJenozv2P+hxDsw9eA7Xo6g==",
}

function read(file) {
  const info = fs.lstatSync(file)
  check(info.isFile() && info.size <= 2 * 1024 * 1024)
  return fs.readFileSync(file)
}

function cached(name) {
  // Look up the immutable content directly. Probe calls never run npm, unpack
  // files on disk, follow registry metadata, or use the project's npm config.
  const hash = Buffer.from(integrity[name], "base64").toString("hex")
  const data = read(path.join(os.homedir(), ".npm", "_cacache", "content-v2", "sha512",
    hash.slice(0, 2), hash.slice(2, 4), hash.slice(4)))
  check(createHash("sha512").update(data).digest("hex") === hash)
  // These two authenticated archives contain plain 512-byte tar headers.
  const tar = gunzipSync(data, { maxOutputLength: 6 * 1024 * 1024 })
  const offset = tar.indexOf("package/umd/" + name + ".development.js\0")
  check(offset >= 0 && offset % 512 === 0)
  const size = Number.parseInt(tar.toString("ascii", offset + 124, offset + 136), 8)
  return tar.subarray(offset + 512, offset + 512 + size)
}

function source(name, version) {
  const data = version === installed
    ? read(path.join(__dirname, "../../node_modules", name, "umd", name + ".development.js"))
    : cached(name)
  check(createHash("sha256").update(data).digest("hex") === bodies[version][name])
  return data.toString("utf8")
}

function loadRuntime(version) {
  check(version === installed || version === optional, "この React 版の模擬画面は未対応です。")
  const sources = {}
  for (const name of Object.keys(bodies[version])) {
    try {
      sources[name] = source(name, version)
    } catch {
      check(false, name + " " + version + " の固定ファイルが不足または不一致です。references/setup.md を確認してください。")
    }
  }
  return { sources, versions: { react: version, "react-dom": version } }
}

module.exports = { loadRuntime }

// This separate, user-invoked setup path cannot be selected by probe input.
function prepare(args) {
  check(args.length === 0 || (args.length === 1 && args[0] === "--allow-download"), "引数が不正です。")
  if (args.length) {
    const { execFileSync } = require("node:child_process")
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "review-ui-"))
    try {
      const env = {
        PATH: process.env.PATH, HOME: os.homedir(), MISE_DATA_DIR: process.env.MISE_DATA_DIR,
        npm_config_userconfig: path.join(tmp, "empty"), npm_config_globalconfig: os.devNull,
        npm_config_update_notifier: "false", npm_config_cache: path.join(os.homedir(), ".npm"),
      }
      for (const name of Object.keys(integrity)) {
        try {
          source(name, optional)
        } catch {
          const url = "https://registry.npmjs.org/" + name + "/-/" + name + "-" + optional + ".tgz"
          execFileSync("npm", ["cache", "add", "--ignore-scripts", "--no-audit", "--no-fund", url],
            { cwd: tmp, env, stdio: "ignore", timeout: 60000 })
        }
      }
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true })
    }
  }
  console.log(JSON.stringify(loadRuntime(optional).versions))
}

if (require.main === module) {
  try {
    prepare(process.argv.slice(2))
  } catch {
    console.error("React / React DOM " + optional + " の固定版を確認できません。references/setup.md を確認してください。")
    process.exitCode = 1
  }
}
