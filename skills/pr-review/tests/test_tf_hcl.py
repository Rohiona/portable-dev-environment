"""HCL structure and source positions, using only synthetic strings."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview.tf_hcl import read_blocks


def references(field):
    return [(kind, name, field.lines[i]) for i, kind, name in field.refs()]


class HCLReaderTest(unittest.TestCase):
    def test_quoted_template_keeps_real_traversals_only(self):
        (block,) = read_blocks(
            "main.tf",
            """resource "example" "app" {
  # var.comment
  path = "var.fake $${app.fake} ${app.real[0].id}.${var.name}" // var.end
  desc = "var.fake != null"
  text = <<-TEXT
    app.sample.id
  TEXT
}""",
        )
        self.assertEqual(references(block.fields["path"]), [("app", "real", 3), ("var", "name", 3)])
        self.assertEqual(references(block.fields["desc"]), [])
        self.assertEqual(references(block.fields["text"]), [])

    def test_crlf_nested_blocks_and_locations(self):
        src = """/* resource "ignored" "placeholder" {} */
resource "example" "app" {
  count = var.name != "" ? 1 : 0
  child {
    target = (
      var.primary != null ? var.primary : null
    )
  }
  child { target = local.alt }
}"""
        (block,) = read_blocks("src/main.tf", src.replace("\n", "\r\n"))
        self.assertEqual(block.ref, "repo/src/main.tf:2")
        self.assertEqual(block.shape["count"], ("var", ".", "name", "!=", '""', "?", "1", ":", "0"))
        self.assertEqual(
            references(block.fields["child[1].target"]),
            [("var", "primary", 6), ("var", "primary", 6)],
        )
        self.assertEqual(references(block.fields["child[2].target"]), [("local", "alt", 9)])

    def test_suffixes_and_indexes_do_not_introduce_extra_roots(self):
        (block,) = read_blocks(
            "main.tf",
            """resource "example" "app" {
  data = [app.base[0].var.foo, app.base.*.id, app.base.var.name]
}""",
        )
        self.assertEqual(references(block.fields["data"]), [("app", "base", 2)] * 3)

    def test_invalid_input_does_not_return_partial_blocks(self):
        self.assertIsNone(read_blocks("main.tf", 'locals { a = 1 }\nresource "bad" "x" {'))


if __name__ == "__main__":
    unittest.main(verbosity=2)
