"use strict"

// One graph per snapshot. Keep the full evidence in the plan; the prompt
// receives a compact rendering only for the comparisons it needs to answer.
const ts = require("typescript")
const { createInputTracer } = require("./slice-inputs.cjs")
const { createForwardTracer } = require("./slice-forward.cjs")

const MAX_SITES = 96,
  MAX_CALLS = 8
function createSlicer(program, root, beforeRoot) {
  const inputs = createInputTracer(program, root)
  const trace = createForwardTracer(program, root, inputs)
  const earlier = beforeRoot && require("./slice-before.cjs").createBefore(beforeRoot)
  const slices = [],
    warnings = new Set()

  function collect(target, site) {
    if (slices.length >= MAX_SITES) {
      warnings.add("値の追跡が件数の上限に達しました。残りの利用先は個別に確認してください。")
      return
    }
    const calls = site.calls.slice(0, MAX_CALLS)
    const row = {
      id: "S" + (slices.length + 1),
      declaration: target.ref,
      name: target.name,
      ref: site.ref,
      changed: site.changed,
      inputs: [],
      routes: [],
      gaps: [],
    }
    slices.push(row)
    if (calls.length < site.calls.length) row.gaps.push("同じ利用先の呼び出し数が上限を超えた")
    try {
      const unique = new Map()
      for (const call of calls) {
        const data = inputs(call)
        for (const item of data.origins) unique.set(item.ref, item)
        row.gaps.push(...data.gaps)
      }
      row.inputs = [...unique.values()]
      row.routes = trace(site.seeds.slice(0, MAX_CALLS), target.keys)
      if (earlier) row.before = earlier(calls[0], site.file)
    } catch {
      row.gaps.push("値の追跡処理が未完了")
      warnings.add("一部の値の追跡が失敗しました。該当箇所は個別に確認してください。")
    }
    row.gaps = [...new Set(row.gaps)]
    return row
  }
  return { collect, slices, warnings, callsFor: (fn) => inputs.callersOf(fn).filter(ts.isCallExpression) }
}

// Compare only unambiguous literal returns. JSX tags, mock results, writes
// and calls are reading aids, never proof that two paths have the same effect.
function literalResults(row) {
  if (!row?.routes.length) return
  const values = []
  for (const route of row.routes) {
    if (route.gaps.length || route.ends.length !== 1) return
    const out = route.ends[0]
    if (out.conditional || out.kind !== "戻り値" || out.label.length >= 80 || out.label === "関数") return
    values.push(out.label)
  }
  return values
}

// A transparent forwarding site can divide values inside a local callee.
function forwarded(site) {
  const paths = site.slice?.routes
  if (!paths?.length || !paths.every((r) => r.linked && !r.gaps.length && r.branches.length && r.ends.length))
    return
  const values = paths.map((r) => JSON.stringify(r.branches))
  if (new Set(values).size < 2) return
  const groups = new Map()
  values.forEach((v, i) => {
    if (!groups.has(v)) groups.set(v, [])
    groups.get(v).push(site.keys[i])
  })
  site.blocks = [...groups.values()]
  site.open = false
  site.tests++
}

// Identical predicates can still disagree at a single final result. Require
// agreement elsewhere and a common result type to avoid unrelated consumers.
function divergentResults(sites, keys) {
  const data = sites.map((site) => ({ site, values: literalResults(site.slice) })).filter((x) => x.values)
  const affected = new Set(),
    differences = new Set()
  for (const a of data)
    for (const b of data) {
      if (a === b || !a.site.changed) continue
      const diff = keys.filter((_, i) => a.values[i] !== b.values[i])
      if (diff.length !== 1) continue
      const i = keys.indexOf(diff[0])
      const type = (v) => (v.startsWith('"') ? "string" : /^-?\d/.test(v) ? "number" : v)
      if (type(a.values[i]) !== type(b.values[i])) continue
      affected.add(a.site)
      affected.add(b.site)
      differences.add(diff[0])
    }
  return { affected, differences }
}

module.exports = { createSlicer, forwarded, divergentResults }
