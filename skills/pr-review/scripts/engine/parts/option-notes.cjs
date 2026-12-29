"use strict"

const common = new Set([
  "true", "false", "null", "undefined", "string", "number", "boolean", "object", "array",
  "default", "none", "auto", "normal", "enabled", "disabled", "option", "options", "value",
  "values", "format", "formats", "type", "mode", "data", "text", "input", "output", "size",
])

// Allow separators at word and number boundaries only. Never interpret a
// supplied string as a regular expression or match part of a longer identifier.
function pattern(term) {
  if (typeof term !== "string" || !/^[\p{L}\p{N}_ -]{4,80}$/u.test(term)) return
  const words = term
    .replace(/(\p{Ll})(\p{Lu})/gu, "$1 $2")
    .replace(/(\p{Lu})(\p{Lu}\p{Ll})/gu, "$1 $2")
    .match(/\p{L}+|\p{N}+/gu)
  const key = words?.join("").toLowerCase()
  if (!key || key.length < 4 || !/\p{L}/u.test(key) || common.has(key)) return
  const edge = "[\\p{L}\\p{N}_-]"
  return new RegExp("(?<!" + edge + ")" + words.join("[ _-]*") + "(?!" + edge + ")", "iu")
}

function comments(ts, sf, member) {
  const text = sf.text
  const leading = ts.getLeadingCommentRanges(text, member.pos)
  if (leading) return leading
  // TypeScript treats a block comment after a comma on the same line as
  // trailing trivia. Only accept it when the member immediately follows it.
  const inline = ts.getTrailingCommentRanges(text, member.pos)?.at(-1)
  if (inline && /^[ \t]*$/.test(text.slice(inline.end, member.getStart(sf)))) return [inline]
  const end = member.end + (text[member.end] === "," ? 1 : 0)
  const after = ts.getTrailingCommentRanges(text, end)?.[0]
  return after?.kind === ts.SyntaxKind.SingleLineCommentTrivia ? [after] : []
}

function description(ts, sf, member) {
  return comments(ts, sf, member)
    .map((r) => sf.text.slice(r.pos + 2, r.end - (r.kind === ts.SyntaxKind.SingleLineCommentTrivia ? 0 : 2)))
    .join("\n")
    .replace(/^[ \t]*\* ?/gm, "")
    .split(/^\s*@\w/m, 1)[0]
    .replace(/\s+/g, " ")
    .trim()
}

function excerpt(sentence, index) {
  if (sentence.length <= 200) return sentence
  const start = Math.max(0, Math.min(index - 50, sentence.length - 198))
  const end = start + 198
  return (start ? "…" : "") + sentence.slice(start, end) + (end < sentence.length ? "…" : "")
}

exports.related = function related({ ts, declaration, used, terms }) {
  const active = new Set(used)
  if (!declaration.members.some((m) => active.has(m.name.text))) return []
  const patterns = [...new Set(terms)].map((term) => ({ term, re: pattern(term) })).filter((p) => p.re)
  if (!patterns.length) return []
  const sf = declaration.getSourceFile(),
    notes = [],
    seen = new Set()
  for (const member of declaration.members) {
    const name = member.name.text
    if (!name || active.has(name)) continue
    for (const sentence of description(ts, sf, member).split(/(?<=[.!?])\s+|(?<=[。！？])/u)) {
      const match = patterns.find(({ re }) => re.test(sentence))
      if (!match) continue
      const note = excerpt(sentence, sentence.search(match.re))
      if (!seen.has(note)) {
        const line = sf.getLineAndCharacterOfPosition(member.getStart(sf)).line + 1
        notes.push({ name, term: match.term, note, line })
        seen.add(note)
      }
      break
    }
  }
  return notes
}
