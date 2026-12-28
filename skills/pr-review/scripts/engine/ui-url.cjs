"use strict"

// Values come from the guest as data. No host object crosses the boundary.
const fields = ["href","origin","protocol","username","password","host","hostname","port","pathname","search","hash"]
module.exports = function urlBridge(op, arg) {
  try {
    if (op === "url") {
      if (typeof arg.input !== "string" || (arg.base != null && typeof arg.base !== "string")) return null
      const url = new URL(arg.input, arg.base ?? undefined)
      if (arg.set) {
        if (!Array.isArray(arg.set) || !fields.includes(arg.set[0]) || arg.set[0] === "origin" || typeof arg.set[1] !== "string") return null
        url[arg.set[0]] = arg.set[1]
      }
      return Object.fromEntries(fields.map(field => [field, url[field]]))
    }
    if (op === "params") {
      if (typeof arg.input !== "string" && !Array.isArray(arg.input)) return null
      const params = new URLSearchParams(arg.input)
      if (arg.op !== "read") {
        if (!["append", "set", "sort", "delete"].includes(arg.op) || !Array.isArray(arg.args)) return null
        params[arg.op](...arg.args)
      }
      return { entries: [...params], text: String(params) }
    }
  } catch {}
  return null
}
