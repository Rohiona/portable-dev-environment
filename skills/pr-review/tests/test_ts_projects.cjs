"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { load, ts } = require("../scripts/engine/ast-try/lib.cjs")

const temp = fs.mkdtempSync(path.join(os.tmpdir(), "ts-projects-"))
const root = path.join(temp, "tree")
const originalDirs = process.env.DIRS
const fn = "export function run() { return 1 }\n"
function put(name, content = fn) {
  const file = path.join(root, name)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, typeof content === "string" ? content : JSON.stringify(content))
}
function caller(name, imports) {
  put(name, Object.entries(imports).map(([id, spec]) =>
    'import { run as ' + id + ' } from ' + JSON.stringify(spec) + ";\n" + id + "();",
  ).join("\n"))
}
function targets(program, file) {
  const source = program.prog.getSourceFile(path.join(root, file))
  assert.ok(source, file)
  const calls = {}
  program.walk(source, (n) => {
    if (ts.isCallExpression(n) && ts.isIdentifier(n.expression)) {
      calls[n.expression.text] = program.resolve(n.expression).map((d) => program.rel(d.getSourceFile().fileName))
    }
  })
  return calls
}

try {
  put("src/legacy.ts")
  put("src/caller.ts", 'import {run} from "@/legacy"; run()')
  put("lib/src/entry.ts")
  put("lib/src/extra.ts")
  put("config/base.json", '// JSONC\n{"compilerOptions":{"paths":{"@pkg/*":["../lib/src/*"],},}}')
  put("apps/tsconfig.json", { extends: "../config/base" })
  caller("apps/worker/index.ts", { inherited: "@pkg/entry" })
  caller("apps/worker/standalone.mts", { inherited: "@pkg/extra" })
  caller("apps/worker/standalone.cts", { inherited: "@pkg/extra" })
  put("apps/web/tsconfig.json", {
    extends: "../tsconfig.json",
    compilerOptions: {
      paths: {
        "@/*": ["./src/*"],
        "@/helpers/*": ["./missing/*", "../other/src/helpers/*", "./src/helpers/*"],
        "@/helpers/exact": ["../../lib/src/extra.ts"],
        "helpers/*": ["./src/helpers/*"],
        "@pkg/*": ["../../lib/src/*"],
      },
    },
  })
  put("apps/other/src/helpers/task.ts")
  put("apps/web/src/helpers/task.ts")
  put("apps/web/src/page.tsx")
  put("apps/web/src/modern.mts")
  put("apps/web/src/common.cts")
  caller("apps/web/src/index.tsx", {
    specific: "@/helpers/task",
    exact: "@/helpers/exact",
    local: "helpers/task",
    sibling: "@pkg/entry",
    relative: "./page.js",
    modern: "./modern.mjs",
    common: "./common.cjs",
    missing: "@/legacy",
  })
  for (const name of ["api", "plugin"]) {
    put(name + "/tsconfig.json", {
      compilerOptions: { baseUrl: "./src", paths: { "@pkg/shared": ["./local"] } },
    })
    put(name + "/src/local/index.ts")
    caller(name + "/src/caller.ts", { shared: "@pkg/shared", legacy: "@/legacy" })
  }

  // Outside files are decoys. Neither symlinks nor untrusted configuration
  // and import paths may make the compiler open them.
  put("../outside/decoy.ts")
  put("../outside/config.json", { compilerOptions: { paths: { decoy: ["../tree/src/legacy"] } } })
  fs.symlinkSync(path.join(temp, "outside"), path.join(root, "linkedDir"))
  fs.symlinkSync(path.join(temp, "outside/decoy.ts"), path.join(root, "linked.ts"))
  fs.symlinkSync(path.join(temp, "outside/config.json"), path.join(root, "linked.json"))
  put("unsafe/tsconfig.json", {
    extends: ["../../outside/config", "../linked.json", "./cycle"],
    compilerOptions: { plugins: [{ name: "./plugin" }] },
  })
  put("unsafe/cycle.json", { extends: "./tsconfig" })
  put("unsafe/plugin.js", 'throw new Error("must not run")')
  put("deep/tsconfig.json", { extends: "./0" })
  for (let i = 0; i < 40; i++) put("deep/" + i + ".json", { extends: "./" + (i + 1) })
  put("deep/40.json", { compilerOptions: { paths: { deep: ["../src/legacy"] } } })
  caller("deep/index.ts", { deep: "deep" })
  put("node_modules/package/index.ts")
  caller("unsafe/index.ts", {
    traversal: "../../outside/decoy",
    symlink: "../linked",
    linkedDir: "../linkedDir/decoy",
    config: "decoy",
    dependency: "package",
  })
  put("unsafe/ref.ts", '/// <reference path="../../outside/decoy.ts" />\n')
  process.env.DIRS = ".,apps,../outside,linkedDir"
  const originalRead = fs.readFileSync
  const opened = []
  let program
  try {
    fs.readFileSync = (file, ...args) => {
      opened.push(fs.realpathSync(file))
      return originalRead(file, ...args)
    }
    program = load(root)
  } finally {
    fs.readFileSync = originalRead
  }
  const prefix = fs.realpathSync(root) + path.sep
  assert.ok(opened.length > 0 && opened.every((f) => f.startsWith(prefix)))
  assert.ok(!opened.some((f) => f.includes("/node_modules/") || f.endsWith(".js")))
  assert.ok(!opened.some((f) => f.endsWith("/deep/40.json")))
  const names = program.srcs.map((s) => program.rel(s.fileName))
  assert.equal(new Set(names).size, names.length)
  assert.ok(!names.some((f) => /^(linked|\.\.|node_modules)/.test(f)))
  assert.deepEqual(targets(program, "unsafe/index.ts"), {
    traversal: [], symlink: [], linkedDir: [], config: [], dependency: [],
  })
  assert.deepEqual(targets(program, "deep/index.ts"), { deep: [] })
  assert.deepEqual(targets(program, "apps/web/src/index.tsx"), {
    specific: ["apps/other/src/helpers/task.ts"],
    exact: ["lib/src/extra.ts"],
    local: ["apps/web/src/helpers/task.ts"],
    sibling: ["lib/src/entry.ts"],
    relative: ["apps/web/src/page.tsx"],
    modern: ["apps/web/src/modern.mts"],
    common: ["apps/web/src/common.cts"],
    missing: [],
  })
  assert.deepEqual(targets(program, "apps/worker/index.ts"), { inherited: ["lib/src/entry.ts"] })
  for (const ext of ["mts", "cts"]) {
    assert.deepEqual(targets(program, "apps/worker/standalone." + ext), { inherited: ["lib/src/extra.ts"] })
  }
  for (const name of ["api", "plugin"]) {
    assert.deepEqual(targets(program, name + "/src/caller.ts"), {
      shared: [name + "/src/local/index.ts"], legacy: ["src/legacy.ts"],
    })
  }
  delete process.env.DIRS
  const legacy = load(root)
  assert.deepEqual(targets(legacy, "src/caller.ts"), { run: ["src/legacy.ts"] })
  assert.equal(legacy.srcs.length, 2)
  console.log("OK")
} finally {
  if (originalDirs === undefined) delete process.env.DIRS
  else process.env.DIRS = originalDirs
  fs.rmSync(temp, { recursive: true, force: true })
}
