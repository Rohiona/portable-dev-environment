"use strict"

const { walk } = require("./context.cjs")
const { limits, isElement, extractor, scorer } = require("./similarity.cjs")
const keep = 5

const same = (a, b) => !!a && a === b
function linked(a, b, primary) {
  if (primary) return true
  if (!b.calls.size) return false
  for (const id of a.calls) if (b.calls.has(id)) return true
  return false
}

function reasons(a, b) {
  const owner = same(a.owner, b.owner)
  const html = same(a.html, b.html)
  const functions = [...a.calls].filter((name) => b.calls.has(name))
  const props = [...a.props].filter((key) => key !== "*" && b.props.has(key))
  const callbacks = a.callback && b.callback
  const staticOnly = !a.props.size && !b.props.size && !functions.length
  const noAnchor = !owner && !functions.length && !props.length && !callbacks
  const thin = staticOnly ? "static" : noAnchor ? "noAnchor" : null
  return { primary: owner || html, owner, html, functions, props, callbacks, thin }
}

// Only a tie touching the cutoff can extend past the retained prefix. Track
// its full size as candidates stream in. A discarded group can never re-enter.
function ranking(channel) {
  let total = 0
  const best = []
  function offer(candidate, score, primary) {
    total++
    const priority = channel === "link" && primary
    let i = 0, tie
    for (; i < best.length; i++) {
      const group = best[i].tie
      if (group.priority !== priority ? priority : score > group.score) break
      if (group.priority === priority && group.score === score) tie = group
    }
    if (tie) tie.size++
    if (i === keep) return
    if (!tie) tie = { priority, score, size: 1 }
    best.splice(i, 0, { candidate, tie })
    if (best.length > keep) best.pop()
  }
  function emit(accept) {
    let tieStart = 1
    best.forEach(({ candidate, tie }, i) => {
      if (i && best[i - 1].tie !== tie) tieStart = i + 1
      accept(candidate, { channel, rank: i + 1, tieStart, tieEnd: tieStart + tie.size - 1, score: tie.score })
    })
    return total
  }
  return { offer, emit }
}

function visit(ctx, coverage, accept) {
  const after = ctx.side === "repo"
  const vector = extractor(ctx)
  for (const sf of ctx.program.getSourceFiles()) {
    if (!ctx.local(sf) || ctx.changed.has(ctx.file(sf)) !== after) continue
    if (after) coverage.afterFiles++
    else coverage.beforeFiles++
    walk(sf, (node) => {
      if (!isElement(node) || (after && !ctx.hit(node))) return
      const v = vector(node, sf)
      if (after) {
        v.key = "q" + coverage.querySites++
        if (v.site.truncated) coverage.truncatedQueries++
      } else {
        v.key = "v" + coverage.candidateSites++
        if (v.site.truncated) coverage.truncatedCandidates++
      }
      accept(v, node)
    })
  }
}

function createRetrieval() {
  const queries = []
  const sites = {}, rows = [], totals = {}
  const coverage = {
    afterFiles: 0, beforeFiles: 0, querySites: 0, candidateSites: 0,
    truncatedQueries: 0, truncatedCandidates: 0, pairs: 0,
  }
  function scan(ctx) {
    const selected = new Map()
    if (ctx.side === "repo") {
      visit(ctx, coverage, (v, node) => {
        queries.push(v)
        sites[v.key] = v.site
        selected.set(v.key, node)
      })
      return selected
    }
    if (!queries.length) return selected
    const scores = scorer(queries)
    const groups = queries.map(() => ({
      link: ranking("link"), change: ranking("change"), shape: ranking("shape"),
    }))
    function offer(v, node) {
      // Release each unselected before vector immediately. The ranking only
      // needs metadata for the reasons, and the node for the caller's lookup.
      const { key, site, meta } = v
      const candidate = { key, site, meta, node }
      scores(v, (i, score) => {
        const a = queries[i].meta
        const primary = same(a.owner, meta.owner) || same(a.html, meta.html)
        const group = groups[i]
        group[site.side === "repo" ? "change" : "shape"].offer(candidate, score, primary)
        if (linked(a, meta, primary)) group.link.offer(candidate, score, primary)
      })
    }
    // Stable tie order for the union is old sites first, then changed sites
    // from different files, each in TypeScript's source and traversal order.
    visit(ctx, coverage, offer)
    coverage.pairs = coverage.querySites * coverage.candidateSites
    if (queries.some((v) => v.site.path !== queries[0].site.path))
      for (const v of queries) offer(v)
    queries.forEach(({ key: q, meta }, i) => {
      totals[q] = {}
      for (const [channel, group] of Object.entries(groups[i])) {
        totals[q][channel] = group.emit((v, hit) => {
          sites[v.key] = v.site
          if (v.node) selected.set(v.key, v.node)
          rows.push({ q, c: v.key, ...hit, ...reasons(meta, v.meta) })
        })
      }
    })
    queries.length = 0
    return selected
  }
  const finish = () => ({ sites, rows, totals, keep, coverage, limits })
  return { scan, finish }
}

module.exports = { createRetrieval }
