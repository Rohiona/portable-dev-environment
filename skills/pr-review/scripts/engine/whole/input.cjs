"use strict"

const { isUtf8 } = require("node:buffer")
const { createHash } = require("node:crypto")
const fs = require("node:fs")
const path = require("node:path")

// Match snapshot.copy_blobs. The worker only accepts the controller's filtered
// trees, never a checkout. The compiler also enumerates unchanged files.
const maxFile = 2 * 1024 * 1024
const maxTree = 160 * 1024 * 1024
const sides = ["before", "repo"]

function directory(folder) {
  if (!path.isAbsolute(folder) || !fs.lstatSync(folder).isDirectory()) throw Error("Invalid directory")
  return fs.realpathSync(folder)
}

function read(file, limit) {
  const stat = fs.lstatSync(file)
  if (!stat.isFile() || stat.nlink !== 1 || stat.size > limit) throw Error("Invalid snapshot file")
  const data = fs.readFileSync(file)
  if (data.includes(0) || !isUtf8(data)) throw Error("Invalid snapshot text")
  return data
}

function checkPath(name) {
  if (
    typeof name !== "string" || name.trim() !== name || /[\\:\x00-\x1f\x7f]/.test(name) ||
    name.split("/").some((part) => !part || part === "." || part === "..")
  ) throw Error("Invalid snapshot path")
}

function verify(folder, tree, changes) {
  // Traverse physical directories before the TS host can read any source or
  // tsconfig. An extra file, symlink or different Git blob invalidates the run.
  const pending = new Set(Object.keys(tree))
  let bytes = 0
  for (const name of pending) checkPath(name)
  const dirs = new Set([folder])
  for (const dir of dirs) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const file = path.join(dir, entry.name)
      if (entry.isDirectory()) {
        dirs.add(file)
        continue
      }
      const name = path.relative(folder, file)
      if (!entry.isFile() || !pending.delete(name)) throw Error("Unexpected snapshot entry")
      const data = read(file, maxFile)
      bytes += data.length
      if (bytes > maxTree) throw Error("Snapshot too large")
      const id = tree[name]
      const hash = createHash(id?.length === 64 ? "sha256" : "sha1")
      hash.update("blob " + data.length + "\0").update(data)
      if (hash.digest("hex") !== id) throw Error("Incorrect snapshot blob")
      const lines = changes.get(name)
      if (lines?.length) {
        let count = data.length && data.at(-1) !== 10 ? 1 : 0
        for (const byte of data) if (byte === 10) count++
        if (lines.at(-1) > count) throw Error("Changed line outside snapshot")
      }
    }
  }
  if (pending.size) throw Error("Missing snapshot file")
}

function input(stage, side) {
  if (!sides.includes(side)) throw Error("Invalid revision")
  stage = directory(stage)
  const spec = JSON.parse(read(path.join(stage, "spec.json"), maxTree))
  const root = directory(spec.root)
  const tree = JSON.parse(read(path.join(root, "tree-id.json"), maxTree))
  for (const key of sides) {
    if (!tree[key] || typeof tree[key] !== "object" || Array.isArray(tree[key]))
      throw Error("Missing snapshot index")
  }

  const changes = new Map()
  if (!Array.isArray(spec.files)) throw Error("Expected changed files")
  for (const change of spec.files) {
    const name = change.path
    checkPath(name)
    if (changes.has(name) || !sides.some((key) => Object.hasOwn(tree[key], name)))
      throw Error("Duplicate or unknown change")
    for (const key of sides) {
      const lines = change[key]
      if (
        !Array.isArray(lines) || !lines.every((n) => Number.isSafeInteger(n) && n > 0) ||
        (lines.length && !Object.hasOwn(tree[key], name))
      ) throw Error("Invalid changed lines")
    }
    const lines = change[side].sort((a, b) => a - b)
    if (lines.some((n, i) => n === lines[i - 1])) throw Error("Duplicate changed line")
    changes.set(name, lines)
  }
  verify(directory(path.join(root, side)), tree[side], changes)
  return { stage, root, tree: tree[side], changes }
}

module.exports = { input }
