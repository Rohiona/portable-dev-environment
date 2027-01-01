"use strict"

const types = {
  jsx: "属性",
  argument: "引数",
  property: "項目",
  variable: "初期化",
  assignment: "代入",
  return: "戻り値",
  arrow: "戻り値",
  array: "配列",
}
const unresolved = new Set(["上限", "循環", "再代入可能", "定義未解決", "呼出先未解決", "空"])
const unique = (values) => [...new Set(values.filter(Boolean))]
function cut(value, length) {
  const chars = [...value.trim().replace(/\s+/g, " ").replaceAll("｜", "|")]
  return chars.length <= length
    ? chars.join("")
    : chars.slice(0, length - 12).join("") + "…" + chars.slice(-11).join("")
}

function columns(row, loc) {
  const { site, source, target, kind } = row
  const range = loc(site) + (site.end === site.line ? "" : "–" + site.end)
  const same = source.name === source.expression
  const start = cut(source.name, same ? 92 : 52)
  let value = same ? "同左" : cut(source.expression, 118)
  const chain = source.path
  const places = unique(chain.map((x) => loc(x.span || x.at)))
  if (chain.length > 1 && chain[0].name !== chain.at(-1).name)
    value = unique([...chain.slice(1).map((x) => cut(x.name, 24)), value]).join(" → ")
  if (unresolved.has(source.stop)) value += "〔" + source.stop + "〕"
  if (places.length) value += " @" + places.join(",")

  let destination = cut(target.name, 57)
  switch (target.status) {
    case "標準型の引数":
      destination += "〔標準型〕"
      break
    case "受け側":
    case "残余引数の参照": {
      const addresses = unique([loc(target.declaration), loc(target.binding)])
      if (addresses.length) destination += " @" + addresses.join(",")
      if (target.bindingName && kind === "jsx" && target.bindingName !== target.name.split(".").at(-1))
        destination += " → " + cut(target.bindingName, 28)
      if (target.status === "残余引数の参照") destination += "〔残余引数〕"
      if (!target.uses.length) destination += "〔宣言まで〕"
      break
    }
    case "記述位置":
      break
    default:
      destination += "〔" + target.status + "〕"
  }
  row.locations = unique(target.uses.map((x) => loc(x.at)))
  const uses = target.uses.slice(0, 2).map((x) => cut(x.use, 36) + " @" + loc(x.at))
  if (target.uses.length > 2) uses.push("他" + (target.uses.length - 2) + "件")
  return [range, types[kind], start, value || "同左", destination, uses.join(" / ") || "—"]
}

// Number by input file order, then AST span and role. Reference labels stay
// separate from semantic identity and can be resolved with labels.json.
function table(files) {
  const order = new Map(files.map(({ path }, i) => [path, i + 1]))
  const labels = {},
    rows = []
  let extra = 0
  function append(side, transfers) {
    const names = new Map()
    function address(place) {
      if (!place) return ""
      const file = place.file
      if (!names.has(file)) {
        const tag = order.has(file) ? (side === "repo" ? "N" : "B") + order.get(file) : "V" + ++extra
        names.set(file, tag)
        labels[tag] = { side, file }
      }
      return names.get(file) + ":" + place.line
    }
    transfers.sort(
      (a, b) =>
        order.get(a.file) - order.get(b.file) ||
        a.start - b.start ||
        a.end - b.end ||
        a.kind.localeCompare(b.kind, "en"),
    )
    for (const row of transfers) {
      row.columns = columns(row, address)
      row.position = rows.length + 1
      rows.push(row)
    }
  }
  return { rows, labels, append }
}
module.exports = { table }
