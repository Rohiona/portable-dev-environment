"use strict"
const ts = require("typescript")
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const os = require("node:os")
const { context, walk } = require("../scripts/engine/impact/context.cjs")
const { makeResolver } = require("../scripts/engine/whole/resolve.cjs")

// Use the same source-only TypeScript host as the graph scanner. React is intentionally absent from the snapshot.
const wide = Array.from({ length: 4100 }, (_, i) => "k" + i + ":0").join(",")
const sources = {
  "a.tsx": `
    import React, { createContext as make, useCallback as wrap, useMemo } from "react"
    export const Ctx = make(null)
    export function normal() {}
    export const direct = () => {}
    export default function Page() { return <div /> }
    export function useAction() {
      function unused() { return () => "wrong" }
      return wrap(function action() {}, [])
    }
    export const useObj = () => {
      const run = useAction()
      return useMemo(() => ({run, nested: {other: direct}, method() {}}), [run])
    }
    export function Provider() {
      const setFoo = React.useCallback(function good() {}, [])
      const obj = React.useMemo(() => ({setFoo, bar: normal}), [setFoo])
      const alias = Ctx
      return <alias.Provider value={obj} />
    }
  `,
  "b.tsx": `
    import * as React from "react"
    export const Ctx = React.createContext(null)
    export function Other() {
      const setFoo = React.useCallback(function bad() {}, [])
      return <Ctx.Provider value={{setFoo}} />
    }
  `,
  "reexport.ts": 'export { default as View, direct as alias, normal as named } from "./a"',
  "main.tsx": `
    import { useContext as readCtx, useRef } from "react"
    import { useSetAtom, useAtom } from "jotai"
    import { Ctx as Context, useObj, useAction as useIt } from "./a"
    import { Ctx as OtherContext } from "./b"
    import { View, named as renamed } from "./reexport"
    import * as ns from "./reexport"
    import { external } from "./external"
    const div = () => "wrong"
    const useX = () => readCtx(Context)
    const x = useX()
    const {setFoo: callFoo, bar} = x
    const {nested: {other}} = useObj()
    const [handler] = [useIt()]
    const ref = useRef(renamed)
    const alias = ref
    alias.current = ns.alias
    const otherRef = useRef(null)
    otherRef.current = function wrong() {}
    function useCallback(arg) { return function shadow() {} }
    const template = { work() {} }
    declare const unrelated: typeof template
    declare const unrelatedNamespace: typeof ns
    function forward(cb) { return cb }
    function recursive() { if (a) return recursive(); return renamed }
    function overload(a: string): void
    function overload(a) {}
    class Thing { task() {} go() { /*instance*/this.task() } }
    const wide = {run: renamed, ${wide}}
    /*limit*/(flag ? renamed : wide.run)()
    /*typed*/unrelated.work()
    /*typedns*/unrelatedNamespace.alias()
    /*forwardA*/forward(renamed)()
    /*forwardB*/forward(ns.alias)()
    /*simple*/renamed()
    /*namespace*/ns.alias()
    /*hook*/useIt()()
    /*method*/useObj().method()
    /*shorthand*/useObj().run()
    /*nested*/other()
    /*tuple*/handler()
    /*ctx*/x.setFoo()
    /*ctx2*/callFoo()
    /*ctx3*/bar()
    /*ctx4*/readCtx(OtherContext).setFoo()
    /*ctx5*/x["setFoo"]?.()
    /*unknown*/x[key]()
    /*ref*/ref.current!()
    /*ref2*/otherRef.current()
    /*shadow*/useCallback(renamed)()
    /*recursion*/recursive()()
    /*overload*/overload("a")
    /*ext*/external()
    /*setter*/useSetAtom(atom)()
    /*setter2*/useAtom(atom)[1]()
    /*jsx*/<View />
    /*intrinsic*/<div />
  `.replace(/\n    (\/\*)/g, ";\n    $1"),
  "external.d.ts": "export declare function external(): void",
}
const expected = {
  limit: [], typed: [], typedns: [], forwardA: ["normal"], forwardB: ["direct"],
  instance: ["task"], simple: ["normal"], namespace: ["direct"], hook: ["action"], method: ["method"],
  shorthand: ["action"], nested: ["direct"], tuple: ["action"], ctx: ["good"], ctx2: ["good"],
  ctx3: ["normal"], ctx4: ["bad"], ctx5: ["good"], unknown: [], ref: ["direct", "normal"],
  ref2: ["wrong"], shadow: ["shadow"], recursion: ["normal"], overload: ["overload"],
  ext: [], setter: [], setter2: [], jsx: ["Page"], intrinsic: [],
}
const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "review-resolve-")))
try {
  const folder = path.join(root, "repo")
  fs.mkdirSync(folder)
  for (const [name, text] of Object.entries(sources)) fs.writeFileSync(path.join(folder, name), text)
  const ctx = context({ root, files: [] }, "repo")
  const files = ctx.program.getSourceFiles().filter(ctx.inSnapshot)
  assert.equal(files.length, Object.keys(sources).length)
  assert.deepEqual(files.filter((file) => file.parseDiagnostics.length).map(ctx.file), [])
  const resolve = makeResolver(ctx, files)
  const tests = new Map()
  walk(ctx.program.getSourceFile(path.join(folder, "main.tsx")), (n) => {
    if (ts.isCallExpression(n) || ts.isJsxSelfClosingElement(n)) {
      const label = n.getFullText().match(/^\s*\/\*(\w+)\*\//)?.[1]
      if (label && !tests.has(label)) tests.set(label, n.expression || n.tagName)
    }
  })
  assert.equal(tests.size, Object.keys(expected).length)
  for (const [label, target] of Object.entries(expected)) {
    const expression = tests.get(label)
    assert.ok(expression, "missing " + label)
    const nodes = resolve(expression)
    assert.ok(nodes.every((n) => ts.isFunctionLike(n) && n.body && ctx.local(n)))
    assert.deepEqual(nodes.map((n) => n.name?.text || n.parent.name?.text).sort(), target, label)
    assert.deepEqual(resolve(expression), nodes, label)
  }
  assert.equal(resolve.limits, 1)
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
