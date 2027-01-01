"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { context } = require("../scripts/engine/impact/context.cjs")
const { collect } = require("../scripts/engine/impact/production-arg.cjs")

const root = fs.mkdtempSync(path.join(os.tmpdir(), "production-arg-"))
function put(file, text) {
  const target = path.join(root, "repo", file)
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.writeFileSync(target, text)
}

try {
  assert.deepEqual(collect(null, []), [])
  put("src/card.ts", `export function make(id, data, labels) { return labels.title }
export const show = labels => labels.title`)
  put("src/index.ts", 'export { make as create, show } from "./card"')
  put("src/other.ts", "export function make(id, data, labels) { return labels.title }")
  const code = `import { create as render } from "@/index"
import * as api from "@/index"
import { make } from "@/other"
import { useTranslation as translate } from "react-i18next"
const alias = render
const { t: label } = translate("catalog")
const subtitle = "detail"
alias(1, {title: "input"}, {
  "title": label('item.title'),
  subtitle,
} as const)
api.show({title: "show"})
make(1, {}, {title: "unrelated"})
function local(render) { render(1, {}, {title: "shadow"}) }
render(1, {}, {title: "first", title: "second"})
render(1, {}, {title: "computed", [key]: 1})
render(1, {}, {title: "spread", ...more})
render(1, {}, {get title() { return "getter" }})
render(...args, {}, {title: "shifted"})
render?.(1, {}, {title: "optional"})
const labels = {title: "indirect"}
render(1, {}, labels)
let mutable = render
mutable(1, {}, {title: "mutable"})
api.create(1, {}, {title: label(key)})
render(1, {}, {title: label("key", {ns: "other"})})
function shadow(label) { render(1, {}, {title: label("shadow")}) }
function custom(useTranslation) {
  const {t} = useTranslation("catalog")
  render(1, {}, {title: t("local")})
}
function options() {
  const {t} = translate("catalog", {keyPrefix: "item"})
  render(1, {}, {title: t("prefixed")})
}
function plain() {
  const {t} = useTranslation("menu")
  render(1, {}, {title: t("a.b.c")})
}`
  put("src/main.ts", code)
  const ignored = 'import { make } from "@/card"; make(1, {}, {title: "ignored"})'
  for (const file of ["a.spec.js", "a.test.tsx", "__tests__/a.ts", "tests/a.ts", "fixtures/a.ts", "a.stories.ts"])
    put(file, ignored)
  put("broken.ts", ignored + "; if (")
  put("type.ts", ignored.replace("import", "import type"))
  const hook = `import { createInstance as make } from "i18next"
import en from "./en/ui.json"
import ui from "./fr/ui.json"
const resources = {en: {ui: en}, fr: {ui}, es: {nav: en}} as const
export const useTranslation = (namespace: N) => {
  const instance = useMemo(() => {
    const i = make({resources, ns: namespace, defaultNS: Array.isArray(namespace) ? namespace[0] : namespace, lng: locale})
    i.init()
    return i
  }, [locale])
  return {t: instance.t as T}
}`
  put("src/local.ts", hook)
  put("src/maps.ts", 'import {default as de} from "@/de/labels.json"\nexport const data = {de: {ui: de}}')
  put("src/named.ts", hook.replace(/import en[^]*?export const/, `import {data as resources} from "./maps"
import {useMemo as memo} from "react"
export const`).replace("useMemo(", "memo(").replace("Array.isArray(namespace) ? namespace[0] : namespace", "namespace")
    .replace("i.init()", "void i.init()"))
  put("src/variants.ts", "export const show = options => options.label")
  const variants = {
    unrelated: hook.replace('"i18next"', '"some-package"'),
    other: hook.replace("instance.t", "another.t"),
    foreign: hook.replace("return i\n", "return something\n"),
    init: hook.replace("i.init()", "other.init()"),
    fixed: hook.replace("ns: namespace", 'ns: "other"'),
    fallback: hook.replace("namespace[0] : namespace", 'namespace[0] : "else"'),
    spread: hook.replace("fr: {ui}", "fr: {ui}, ...overrides"),
    wrong: hook.replace("ui: en", "nav: en").replace("fr: {ui}", "fr: {nav: ui}"),
    skipped: hook.replace("i.init()", "i.init({ns: 'other'})"),
    async: hook.replace("useMemo(()", "useMemo(async ()"),
    typed: hook.replace("import en from", "import type en from").replace("import ui from", "import type ui from"),
  }
  for (const [name, text] of Object.entries(variants)) put("src/" + name + ".ts", text)
  put("src/use.ts", 'import {show} from "./variants"\n' + ["local", "named", ...Object.keys(variants)].map(name =>
    `import {useTranslation as use_${name}} from "./${name}"
const {t: t_${name}} = use_${name}("ui")
show({label:t_${name}("category.key")})`).join("\n"))
  const ctx = context({ root, files: [] }, "repo")
  const [make, show] = ctx.program.getSourceFile(path.join(root, "repo/src/card.ts")).statements
  const title = { fn: make, index: 2, field: "title" }
  const [rows, input, subtitle, other, absent, repeated] = collect(ctx, [
    title,
    { ...title, index: 1 },
    { ...title, field: "subtitle" },
    { fn: show.declarationList.declarations[0].initializer, index: 0, field: "title" },
    { ...title, field: "absent" },
    title,
  ])
  assert.deepEqual(rows[0], {
    call: { file: "src/main.ts", line: 8, end: 11, start: code.indexOf("alias(") },
    site: { file: "src/main.ts", line: 9, end: 9, start: code.indexOf("label('") },
    expression: "label('item.title')",
    lookup: { key: "item.title", namespace: "catalog" },
  })
  assert.deepEqual(rows.map(r => r.expression), [
    "label('item.title')", "label(key)", 'label("key", {ns: "other"})', 'label("shadow")',
    't("local")', 't("prefixed")', 't("a.b.c")',
  ])
  for (const row of rows.slice(1, -1)) assert.ok(!("lookup" in row))
  assert.deepEqual(rows.at(-1).lookup, { key: "a.b.c", namespace: "menu" })
  assert.deepEqual(input.map(r => r.expression), ['"input"'])
  assert.deepEqual(subtitle.map(r => r.expression), ["subtitle"])
  assert.deepEqual(other.map(r => r.expression), ['"show"'])
  assert.deepEqual(absent, [])
  assert.deepEqual(repeated, rows)
  const variant = ctx.program.getSourceFile(path.join(root, "repo/src/variants.ts")).statements[0]
  const [wrappers] = collect(ctx, [{fn: variant.declarationList.declarations[0].initializer, index: 0, field: "label"}])
  assert.equal(wrappers.length, 2 + Object.keys(variants).length)
  assert.deepEqual(wrappers[0].lookup, {
    key: "category.key", namespace: "ui",
    hook: { file: "src/local.ts", line: 5, end: 12, start: hook.indexOf("useTranslation") },
    catalogs: [
      { language: "en", from: "./en/ui.json", site: { file: "src/local.ts", line: 2, end: 2, start: hook.indexOf("import en") } },
      { language: "fr", from: "./fr/ui.json", site: { file: "src/local.ts", line: 3, end: 3, start: hook.indexOf("import ui") } },
    ],
  })
  assert.deepEqual(wrappers[1].lookup?.catalogs, [
    { language: "de", from: "@/de/labels.json", site: { file: "src/maps.ts", line: 1, end: 1, start: 0 } },
  ])
  for (const row of wrappers.slice(2)) assert.ok(!("lookup" in row), row.expression)
  console.log("OK")
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
