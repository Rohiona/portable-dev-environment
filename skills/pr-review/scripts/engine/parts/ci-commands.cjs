"use strict"

// Read only the YAML nodes we need. Never evaluate expressions, expand aliases,
// run a shell, or return arbitrary run/env text in the result.
const fs = require("node:fs")
const path = require("node:path").posix
const { parseDocument, LineCounter, isMap, isSeq, isScalar } = require("yaml")

const literal = (v) => typeof v === "string" ? v : ""
const safe = (s) => s.length <= 512 && /^[a-zA-Z0-9._@/ -]+$/.test(s) &&
  !/(^|\/)\.(?:env|aws|ssh|kube|git)(?:$|[./])/.test(s)
const list = (v) => [...new Set(v)]
const rootName = /^\$(?:GITHUB_WORKSPACE|\{GITHUB_WORKSPACE\})(?:\/|$)/

function paths(bases, arg, context) {
  if (!arg) return []
  const variable = /\$(?:\{(\w+)\}|(\w+))|%matrix:([\w-]+)%/.exec(arg)
  const loop = context?.loop
  const options = variable?.[3] ? context?.matrix.get(variable[3]) :
    loop && (variable?.[1] || variable?.[2]) === loop.key ? loop.values : null
  const values = options ? options.map((s) => arg.replace(variable[0], s)) : [arg]
  if (!values.length || values.length * bases.length > 64) return []
  const out = []
  for (let value of values) {
    if (!value) return []
    const fromRoot = rootName.test(value)
    if (fromRoot) value = value.replace(rootName, "") || "."
    if (!safe(value) || path.isAbsolute(value)) return []
    for (const base of fromRoot ? ["."] : bases) {
      const dir = path.join(base, value).replace(/\/$/, "")
      if (dir === ".." || dir.startsWith("../") || !safe(dir)) return []
      out.push(dir)
    }
  }
  return list(out)
}

// A literal subset, with line numbers preserved through backslash continuations.
// Stop on shell constructs which might turn following lines into data.
function* statements(text, line, warn) {
  let quote = "", word = "", words = [], start = line
  const flush = () => {
    if (word) words.push(word)
    word = ""
  }
  for (let i = 0; i <= text.length; i++) {
    const ch = text[i] || "\n"
    if (!word && !words.length && !/\s/.test(ch)) start = line
    if (ch === "\\" && quote !== "'") {
      if (text[i + 1] === "\n") line++
      else word += text[i + 1] === "$" ? "?" : text[i + 1] || ""
      i++
    } else if (quote) {
      if (ch === quote) quote = ""
      else word += quote === "'" && ch === "$" ? "?" : ch
      if (ch === "\n") line++
    } else if (ch === "'" || ch === '"') quote = ch
    else if (ch === "#" && !word) {
      while (i < text.length && text[i] !== "\n") i++
      i--
    } else if (text.startsWith("<<", i) || text.startsWith("$(", i) || ch === "\x60") {
      warn(line, "展開やヒアドキュメントを含むスクリプトの残りは未確認")
      return
    } else if ("\n;&|".includes(ch)) {
      flush()
      const op = (ch === "&" || ch === "|") && text[i + 1] === ch ? ch + text[++i] : ch
      if (words.length) yield { words, line: start, op }
      words = []
      if (ch === "\n") line++
    } else if (/\s/.test(ch)) flush()
    else word += ch
  }
  if (quote) warn(line, "引用符を解釈できない")
}

function command(words, dirs, context, env) {
  const [exe, ...args] = words
  if (exe === "terraform") {
    if (args[0]?.startsWith("-chdir=")) dirs = paths(dirs, args.shift().slice(7), context)
    if (args.shift() !== "init") return
    const locks = args.flatMap((a, i) => /^--?lockfile=/.test(a) ? [a.slice(a.indexOf("=") + 1)] :
      /^--?lockfile$/.test(a) ? [args[i + 1]] : [])
    const mode = !locks.length ? "write" : locks.length === 1 && locks[0] === "readonly" ? "frozen" : "unknown"
    const dynamic = args.some((a) => a.startsWith("$")) || env.some((v) => /^TF_CLI_ARGS(?:_init)?$/.test(v))
    return { kind: "terraform", dirs, mode: dynamic ? "unknown" : mode }
  }
  if (exe !== "npm") return
  let mode, disabled = false, unknown = env.some((v) => /^npm_config_(?:package_lock|global|prefix)$/i.test(v))
  for (const [i, arg] of args.entries()) {
    if (arg === "--prefix" || arg.startsWith("--prefix=")) {
      dirs = paths(dirs, arg === "--prefix" ? args[i + 1] : arg.slice(9), context)
    } else if (args[i - 1] === "--prefix") continue
    else if (!mode && ["i", "install", "ci", "clean-install"].includes(arg))
      mode = arg === "ci" || arg === "clean-install" ? "frozen" : "write"
    else if (arg === "--no-package-lock" || arg === "--package-lock=false") disabled = true
    else if (arg === "--package-lock" || arg.startsWith("--package-lock=")) unknown = true
    else if (!mode && !arg.startsWith("-")) return
    else if (!arg.startsWith("-") || /^(?:-g|--global|--package-lock-only|--dry-run|--workspace|-w)(?:=|$)/.test(arg)) unknown = true
  }
  if (mode) return { kind: "npm", dirs, mode: unknown ? "unknown" : disabled && mode === "write" ? "disabled" : mode }
}

function guard(words, dirs, context, pending) {
  if (words[0] !== "git" || words[1] !== "diff") return
  const flags = words.slice(2)
  if (!flags.some((s) => s === "--exit-code" || s === "--quiet")) return
  if (flags.some((s) => s.startsWith("-") && !["--", "--exit-code", "--quiet"].includes(s))) return
  const targets = flags.filter((s) => !s.startsWith("-"))
  const files = targets.flatMap((s) => paths(dirs, s, context))
  for (const row of pending) {
    if (!row.dirs.length || row.mode !== "write") continue
    const lock = row.kind === "terraform" ? ".terraform.lock.hcl" : "package-lock.json"
    if (!targets.length || row.dirs.every((d) => files.includes(path.join(d, lock)))) row.mode = "guarded"
  }
}

function scan(text) {
  const lineCounter = new LineCounter()
  const doc = parseDocument(text, { lineCounter, logLevel: "silent", version: "1.2" })
  if (doc.errors.length || doc.warnings.length || !isMap(doc.contents)) throw new Error()
  const commands = [], warnings = new Set()
  const warn = (line, msg) => warnings.add(line + "行　" + msg)
  const pos = (node) => lineCounter.linePos(node.range[0]).line
  const jobs = doc.get("jobs")
  if (!isMap(jobs)) throw new Error()
  for (const { key, value } of jobs.items) {
    if (!isScalar(key) || !/^[a-zA-Z_][\w-]{0,99}$/.test(literal(key.value)) || !isMap(value)) {
      warn(pos(key), "ジョブ定義が未対応")
      continue
    }
    const job = key.value, steps = value.get("steps"), pending = []
    if (!isSeq(steps)) {
      warn(pos(key), "外部定義またはステップが未対応")
      continue
    }
    const matrix = new Map()
    const axes = value.getIn(["strategy", "matrix"])
    if (isMap(axes) && !axes.has("include") && !axes.has("exclude")) {
      for (const { key: axis, value: choices } of axes.items) {
        if (!isSeq(choices) || choices.items.length > 64) continue
        if (choices.items.every((n) => isScalar(n) && safe(literal(n.value))))
          matrix.set(axis.value, choices.items.map((n) => n.value))
      }
    }
    for (const step of steps.items) {
      if (!isMap(step)) { warn(pos(key), "ステップ定義が未対応"); continue }
      const run = step.get("run", true)
      if (!run) continue
      if (!isScalar(run) || typeof run.value !== "string") { warn(pos(key), "実行行が未対応"); continue }
      const option = (k) => step.get(k) ?? value.getIn(["defaults", "run", k]) ?? doc.getIn(["defaults", "run", k])
      const shell = option("shell")
      const start = pos(run) + Number(run.type.startsWith("BLOCK_"))
      if (shell && !/^(?:bash|sh)(?: |$)/.test(literal(shell))) {
        warn(start, "未対応のシェル")
        continue
      }
      const env = [doc, value, step].flatMap((d) => {
        const e = d.get("env")
        return isMap(e) ? e.items.map((i) => literal(i.key?.value)) : []
      })
      const workspace = (s) => s.replace(/\$\{\{\s*github\.workspace\s*\}\}/g, "$GITHUB_WORKSPACE")
        .replace(/\$\{\{\s*matrix\.([\w-]+)\s*\}\}/g, "%matrix:$1%")
      const context = { matrix }
      let dirs = paths(["."], workspace(literal(option("working-directory") ?? ".")), context)
      let conditional = step.has("if") || step.has("continue-on-error")
      let previous = "\n"
      for (const { words, line, op } of statements(workspace(run.value), start, warn)) {
        const standalone = ["\n", ";"].includes(previous) && ["\n", ";"].includes(op)
        previous = op
        if (words[0] === "for") {
          const args = words.slice(3)
          context.loop = { key: words[1], values: words[2] === "in" && args.length <= 64 && args.every(safe) ? args : [] }
          continue
        }
        if (words[0] === "done") { context.loop = null; continue }
        if (["if", "elif", "else", "while", "until", "then"].includes(words[0])) conditional = true
        if (["do", "then", "if", "else", "elif"].includes(words[0])) words.shift()
        if (words[0] === "set" && words.includes("+e")) conditional = true
        if (words[0] === "export") {
          env.push(...words.slice(1).map((s) => s.split("=")[0]))
          continue
        }
        const vars = []
        while (/^[a-zA-Z_]\w*=/.test(words[0])) vars.push(words.shift().split("=")[0])
        if (!words.length) { env.push(...vars); continue }
        if (words[0] === "cd") {
          dirs = context.loop ? [] : paths(dirs, words[1], context)
          continue
        }
        if (!conditional && standalone) guard(words, dirs, context, pending)
        const row = command(words, dirs, context, env.concat(vars))
        if (!row) continue
        if (!row.dirs.length) warn(line, "作業先を特定できない")
        if (row.mode === "unknown") warn(line, "依存の固定条件を特定できない")
        pending.push({ ...row, job, line })
        if (commands.length + pending.length > 512) throw new Error()
      }
    }
    commands.push(...pending)
  }
  return { commands, warnings: [...warnings] }
}

try {
  const input = JSON.parse(fs.readFileSync(0, "utf8"))
  if (typeof input.text !== "string" || input.text.length > 2 * 1024 * 1024) throw new Error()
  process.stdout.write(JSON.stringify(scan(input.text)))
} catch {
  process.stdout.write(JSON.stringify({ commands: [], warnings: ["CI の YAML を静的に解析できませんでした"] }))
}
