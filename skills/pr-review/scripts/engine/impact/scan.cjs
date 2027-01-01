"use strict"

const fs = require("node:fs")
const path = require("node:path")
const { context } = require("./context.cjs")
const { extract } = require("./extract.cjs")
const transfers = require("./transfers.cjs")
const { table } = require("./table.cjs")
const { annotate } = require("./annotate.cjs")
const flow = require("./flow.cjs")

const sides = ["repo", "before"]
function validate({ root, files }) {
  if (!path.isAbsolute(root) || !fs.lstatSync(root).isDirectory() || !Array.isArray(files))
    throw Error("Expected a filtered snapshot and a changed file list")
  const paths = new Set()
  for (const change of files) {
    const name = change.path
    if (
      typeof name !== "string" ||
      name.split("/").some((part) => !part || part === "." || part === "..") ||
      name.includes("\0") ||
      paths.has(name)
    )
      throw Error("Invalid or duplicate changed path")
    paths.add(name)
    for (const side of sides) {
      if (!Array.isArray(change[side]) || !change[side].every((n) => Number.isSafeInteger(n) && n > 0))
        throw Error("Expected positive line numbers")
    }
  }
}

function scan(spec, output) {
  validate(spec)
  if (!fs.lstatSync(output).isDirectory() || fs.readdirSync(output).length)
    throw Error("Expected an empty output directory")
  function write(name, data) {
    fs.writeFileSync(path.join(output, name + ".json"), JSON.stringify(data), { flag: "wx", mode: 0o600 })
  }
  fs.mkdirSync(path.join(output, "raw"), { mode: 0o700 })
  const result = table(spec.files)
  // Reuse each frozen program. Only the selected positions and their ancestors
  // cross the boundary between revisions, never a TypeScript node.
  const search = spec.jsx ? require("./retrieval.cjs").createRetrieval() : null
  const tree = { nodes: {}, locations: {} }
  // Discard all AST references before creating the other revision's program.
  function revision(side) {
    const ctx = context(spec, side)
    write("raw/" + side, extract(ctx))
    const rows = transfers.scan(ctx)
    result.append(side, rows)
    if (spec.decisions) {
      const decisions = require("./decision-routes.cjs").scan(ctx)
      decisions.contracts = require("./contract-facts.cjs").scan(ctx, rows)
      write(side + "-decisions", decisions)
    }
    write("units-" + side, annotate(ctx, rows))
    write(side + "-routes", flow.scan(ctx))
    if (search) {
      const selected = search.scan(ctx)
      const parents = require("./parents.cjs").traceParents(ctx, selected)
      Object.assign(tree.nodes, parents.nodes)
      Object.assign(tree.locations, parents.locations)
    }
  }
  for (const side of sides) revision(side)
  if (search) write("jsx", { ...search.finish(), ...tree })
  write("files", spec.files)
  write("labels", result.labels)
  write("all", result.rows)
}
if (require.main === module) scan(JSON.parse(fs.readFileSync(process.argv[2], "utf8")), process.argv[3])
module.exports = { scan }
