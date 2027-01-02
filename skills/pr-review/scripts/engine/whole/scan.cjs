"use strict"

const { input } = require("./input.cjs")
const { writeGraph } = require("./graph.cjs")
const { index } = require("./syntax.cjs")
const { makeResolver } = require("./resolve.cjs")
const { links } = require("./links.cjs")
const { state } = require("./state.cjs")

function scan(stage, side) {
  const started = Date.now()
  const snapshot = input(stage, side)
  return writeGraph(snapshot.stage, side, (output) => {
    const syntax = index(snapshot, side, output)
    const { ctx, files, stats } = syntax
    const valid = new Set(files)
    function localDecl(n) {
      const d = ctx.declaration(n)
      if (d && output.has(d) && valid.has(d.getSourceFile())) return d
    }
    const resolve = ctx && makeResolver(ctx, files)
    const graph = { ...syntax, edge: output.edge, resolve, localDecl }
    stats.unlinked = links(graph)
    // Reuse the actual symbols and offsets emitted into the revision graph.
    stats.libraryCalls = require("./library-calls.cjs").collect(graph, snapshot.changes)
    stats.states = state(graph)
    stats.resolutionLimits = resolve?.limits || 0
    stats.elapsed = (Date.now() - started) / 1000
    stats.rss = process.resourceUsage().maxRSS
    return stats
  })
}

if (require.main === module) {
  try {
    scan(process.argv[2], process.argv[3])
  } catch {
    // Never relay parser messages, node text or local paths to a review log.
    process.stderr.write("Could not index the filtered snapshot.\n")
    process.exitCode = 1
  }
}

module.exports = { scan }
