"use strict"
const assert = require("node:assert/strict")
const ts = require("typescript")
const { related } = require("../scripts/engine/parts/option-notes.cjs")

function fixture(rows) {
  const text = ["export declare enum Settings {", ...rows, "}"].join("\r\n")
  const declaration = ts.createSourceFile("settings.d.ts", text, ts.ScriptTarget.Latest, true).statements[0]
  return (terms, used = ["Active"]) => related({ ts, declaration, used, terms })
}

const note = "Format 42 (also called ABC-42) uses special delimiters."
const options = fixture([
  "  /** Format 42 is supported. */",
  "  Active, // Format 42 belongs to the preceding member.",
  "  Other,",
  "  /**",
  "   * Select a delimiter. Format 42 (also called",
  "   * ABC-42) uses special delimiters. Extra details.",
  "   */",
  "  Delimiters,",
  "  /** " + note + " */",
  "  Copy,",
  "  /** Other option.",
  "   * @example Format 42",
  "   */",
  "  Example,",
  "  WithoutNote = 'Format42',",
])
for (const term of ["Format_42", "Format42", "FORMAT-42", "abc42"]) {
  assert.deepEqual(options([term, term, "ABC_42"]), [{ name: "Delimiters", term, note, line: 9 }])
}
assert.deepEqual(options(["Format42"], []), [])
assert.deepEqual(options(["Format42"], ["Unrelated"]), [])
assert.deepEqual(options(["Format42"], ["Active", "Delimiters", "Copy"]), [])
assert.deepEqual(options([]), [])

const partial = fixture([
  "  Active,",
  "  /** Format 421, PreFormat42, Format42X, NEW_FORMAT_42 and Format-42-extra. */",
  "  Similar,",
  "  /** Default mode, type, format, value, true, false, TXT and 12345. */",
  "  Generic,",
])
assert.deepEqual(partial(["Format42", "Format_42", ".*", "Format[42]"]), [])
assert.deepEqual(partial(["DEFAULT", "mode", "type", "format", "value", "true", "false", "TXT", "12345"]), [])

const styles = fixture([
  "  Active, /** Fine Mode keeps spacing. */ 'Spacing',",
  "  // Keep the header for",
  "  // FINE_MODE.",
  "  Header,",
  "  /* FineMode needs padding. */ Padding,",
  "  Footer, // Fine-mode adds a footer.",
  "  Other,",
  "  /** For ABC Files only. */ Special,",
])
assert.deepEqual(styles(["FineMode"]), [
  { name: "Spacing", term: "FineMode", note: "Fine Mode keeps spacing.", line: 2 },
  { name: "Header", term: "FineMode", note: "Keep the header for FINE_MODE.", line: 5 },
  { name: "Padding", term: "FineMode", note: "FineMode needs padding.", line: 6 },
  { name: "Footer", term: "FineMode", note: "Fine-mode adds a footer.", line: 7 },
])
assert.deepEqual(styles(["ABCFiles"]), [
  { name: "Special", term: "ABCFiles", note: "For ABC Files only.", line: 9 },
])

const long = fixture([
  "  Active,",
  "  /** " + "word ".repeat(80) + "Format 42 uses delimiters. */",
  "  Long,",
])
const [result] = long(["Format42"])
assert(result.note.length <= 200)
assert.match(result.note, /Format 42 uses delimiters\.$/)
console.log("OK")
