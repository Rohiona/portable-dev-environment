"use strict"

const { createHash } = require("node:crypto")
const fs = require("node:fs")
const path = require("node:path")

const stride = 1_000_000_000
// Multiple imports, guards and dependency expressions can revisit a single
// relation. All other edges are generated once per syntax occurrence or
// deduplicated target. Avoid retaining a second copy of the graph in memory.
const repeated = new Set([
  "IMPORT", "GATE_ON", "GATE_OFF", "CHECKS_FIELD", "LOOKUP_FIELD", "REJECT_TEST", "WATCHES", "WRITES",
])

function csv(file, header) {
  const fd = fs.openSync(file, "wx", 0o600)
  let buffer = header + "\n"
  function flush() {
    fs.writeFileSync(fd, buffer)
    buffer = ""
  }
  return {
    append(row) {
      buffer += row + "\n"
      if (buffer.length > 500_000) flush()
    },
    close() {
      try {
        flush()
      } finally {
        fs.closeSync(fd)
      }
    },
  }
}

const quote = (text) => '"' + text.replaceAll('"', '""') + '"'

// Keep entire keys, spacing and quote style. Never merge long expressions or
// literals on the strength of a common prefix. Emit only one physical CSV line.
function label(text) {
  if (text.length > 2048) return "@sha256:" + createHash("sha256").update(text).digest("hex")
  if (text.startsWith("@") || /[\r\n\u2028\u2029\x00]/u.test(text))
    return "@text:" + JSON.stringify(text).replaceAll("\u2028", "\\u2028").replaceAll("\u2029", "\\u2029")
  return text
}

function writeGraph(stage, side, scan) {
  const output = (name) => path.join(stage, side + "-" + name)
  const files = new Map()
  const ids = new WeakMap()
  const counts = Object.create(null)
  const kinds = Object.create(null)
  const seen = new Set()
  const first = side === "before" ? 0 : stride
  let last = first, changedNodes = 0, edges
  const nodes = csv(output("nodes.csv"), "id,rev,file,kind,name,lo,hi,start,stop,changed")

  function node(value, file, kind, name, lo, hi, start, stop, changed) {
    if (++last >= first + stride) throw Error("Node ID overflow")
    if (value) {
      if (ids.has(value)) throw Error("Duplicate syntax node")
      ids.set(value, last)
    } else {
      if (files.has(file)) throw Error("Duplicate file node")
      files.set(file, last)
    }
    kinds[kind] = (kinds[kind] || 0) + 1
    if (changed) changedNodes++
    nodes.append([last, side, quote(file), kind, quote(label(name)), lo, hi, start, stop, changed].join(","))
    return last
  }

  function edge(source, target, rel) {
    const from = typeof source === "number" ? source : ids.get(source)
    const to = ids.get(target)
    if (!to || !Number.isInteger(from) || from <= first || from > last) throw Error("Missing graph node")
    if (from === to) return
    const row = from + "," + to + "," + rel
    if (repeated.has(rel)) {
      if (seen.has(row)) return
      seen.add(row)
    }
    edges.append(row)
    counts[rel] = (counts[rel] || 0) + 1
  }

  let stats
  try {
    edges = csv(output("edges.csv"), "src,dst,rel")
    stats = scan({ node, edge, has: (value) => ids.has(value) })
  } finally {
    try {
      nodes.close()
    } finally {
      edges?.close()
    }
  }

  Object.assign(stats, { side, files: files.size, ast: last - first - files.size, counts, kinds, changedNodes })
  const options = { flag: "wx", mode: 0o600 }
  fs.writeFileSync(output("files.json"), JSON.stringify(Object.fromEntries(files)), options)
  fs.writeFileSync(output("stats.json"), JSON.stringify(stats, null, 2), options)
  return stats
}

module.exports = { writeGraph }
