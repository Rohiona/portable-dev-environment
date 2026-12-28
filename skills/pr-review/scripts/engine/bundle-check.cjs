"use strict"

// A two-run import check, not a project build. esbuild can only load the
// supplied chain and one control module. No project plugins or output are run.
const path = require("node:path").posix
const esbuild = require("esbuild-wasm")
const namespace = "snapshot"
const missing = "fixed-target-absent"
const loaders = {
  ".ts": "ts", ".tsx": "tsx", ".mts": "ts", ".cts": "ts",
  ".js": "js", ".jsx": "jsx", ".mjs": "js", ".cjs": "js",
}

function valid(name) {
  return typeof name === "string" && name.length > 0 && name.length <= 4096 &&
    !/[\x00-\x1f\\:*?]/.test(name) && !name.split("/").some((s) => !s || s === "." || s === "..")
}

function source(name) {
  return valid(name) && Object.hasOwn(loaders, path.extname(name)) && !/\.d\.[cm]?ts$/.test(name)
}

// Recover only the literal "prefix/..." -> "root/...<ext>" rule recognized
// by the static checker. Never compile a regexp from the source.
function aliasRule(issue) {
  const match = /^([@#$a-zA-Z0-9_-]+\/)(.+)$/.exec(issue.specifier)
  const ext = path.extname(issue.expected)
  if (!match || !valid(match[2])) return
  const suffix = match[2] + ext
  if (issue.expected !== suffix && !issue.expected.endsWith("/" + suffix)) return
  const root = issue.expected.slice(0, -suffix.length)
  return (spec) => {
    if (!spec.startsWith(match[1])) return
    const tail = spec.slice(match[1].length)
    if (valid(tail)) return root + tail + ext
  }
}

function follows(files, alias, importer, spec, next) {
  if (!/^\.\.?\//.test(spec)) return alias(spec) === next
  const stem = path.join(path.dirname(importer), spec)
  if (!valid(stem)) return false
  const candidates = [stem]
  for (const ext of Object.keys(loaders)) candidates.push(stem + ext, stem + "/index" + ext)
  if (/\.[cm]?js$/.test(stem)) candidates.push(stem.replace(/js$/, "ts"))
  const matches = candidates.filter((name) => files.has(name))
  return matches.length === 1 && matches[0] === next
}

async function trial(issue, files, alias, target) {
  const next = new Map(issue.chain.slice(1).map((name, i) => [issue.chain[i], name]))
  const loaded = new Set()
  let hits = 0, externalized = 0, absent = false, failedAtImport = false, passed = false
  const virtual = (name) => ({ path: name, namespace })
  const plugin = {
    name: namespace,
    setup(build) {
      build.onResolve({ filter: /.*/ }, (args) => {
        if (args.kind === "entry-point" && args.path === issue.entry) return virtual(issue.entry)
        if (args.namespace !== namespace) return { errors: [{ text: "unexpected-namespace" }] }
        if (!["import-statement", "dynamic-import", "require-call"].includes(args.kind))
          return { errors: [{ text: "unsupported-import" }] }
        if (args.importer === issue.file && args.path === issue.specifier) {
          hits++
          return virtual(target)
        }
        const to = next.get(args.importer)
        if (to && follows(files, alias, args.importer, args.path, to)) return virtual(to)
        externalized++
        return { external: true }
      })
      build.onLoad({ filter: /.*/, namespace }, ({ path: name }) => {
        if (!files.has(name)) {
          absent = name === issue.expected
          return { errors: [{ text: missing }] }
        }
        loaded.add(name)
        return { contents: files.get(name), loader: loaders[path.extname(name)] }
      })
    },
  }
  try {
    await esbuild.build({
      entryPoints: [issue.entry], plugins: [plugin], bundle: true, write: false,
      platform: "neutral", format: "esm", logLevel: "silent", absWorkingDir: "/", tsconfigRaw: {},
    })
    passed = loaded.has(target)
  } catch (err) {
    const failure = err.errors?.length === 1 && err.errors[0]
    failedAtImport = absent && failure?.pluginName === namespace && failure.text === missing &&
      failure.location?.file === namespace + ":" + issue.file && failure.location.line === issue.line
  }
  // esbuild skips imports erased by the TS transform before onResolve.
  const reached = hits === 1 && issue.chain.every((file) => loaded.has(file))
  return { passed: reached && passed, failedAtImport: reached && failedAtImport, externalized }
}

async function main() {
  let raw = ""
  process.stdin.setEncoding("utf8")
  for await (const part of process.stdin) {
    raw += part
    if (raw.length > 8 * 1024 * 1024) throw new Error()
  }
  const { issue, files: sources } = JSON.parse(raw)
  if (!sources || typeof sources !== "object" || Array.isArray(sources)) throw new Error()
  const files = new Map(Object.entries(sources))
  let bytes = 0
  for (const [name, content] of files) {
    if (!valid(name) || typeof content !== "string") throw new Error()
    bytes += Buffer.byteLength(content)
  }
  const chain = issue.chain
  if (files.size > 128 || bytes > 4 * 1024 * 1024 || issue.kind !== "fixed-extension" ||
      !Array.isArray(chain) || !chain.length || chain.length > 64 || chain.at(-1) !== issue.file ||
      chain[0] !== issue.entry || chain.length !== new Set(chain).size || !chain.every(source) ||
      !Number.isSafeInteger(issue.line) || issue.line < 1 || !valid(issue.specifier) ||
      !source(issue.expected) || (issue.resolved != null && !source(issue.resolved))) throw new Error()

  const result = {
    ok: true, confirmed: false, engine: "esbuild-wasm", version: esbuild.version,
    fixedFailed: false, controlPassed: false, externalized: 0,
  }
  const alias = aliasRule(issue)
  if (!alias || files.has(issue.expected) || !files.has(issue.resolved) ||
      chain.includes(issue.resolved) || !chain.every((name) => files.has(name)))
    return { ...result, reason: "固定パスの規則または比較に必要なファイルを確認できません。" }

  const fixed = await trial(issue, files, alias, issue.expected)
  const control = await trial(issue, files, alias, issue.resolved)
  const confirmed = fixed.failedAtImport && control.passed
  return {
    ...result, confirmed, fixedFailed: fixed.failedAtImport, controlPassed: control.passed,
    externalized: Math.max(fixed.externalized, control.externalized),
    reason: confirmed ? "限定ビルドで指定の import が固定先で失敗し、通常の解決候補で成功しました。"
      : "限定ビルドでは指定の import による失敗と対照の成功を確認できませんでした。",
  }
}

main().catch(() => ({ ok: false, error: "限定ビルドの入力または実行を確認できません。" }))
  .then((result) => process.stdout.write(JSON.stringify(result)))
  .finally(() => esbuild.stop())
