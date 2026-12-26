"""Regression cases for condition coverage and partial corrections. No provider calls."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ROOT))
from prreview.terraform import analyze
from prreview.tf_worker import sources


class Conditions(unittest.TestCase):
    def test_both_values_guarded_in_either_order(self):
        before = {"a.tf": 'output "old" { value = var.route != "" }'}
        for guard in (
            '(null != var.route) && ("" != var.route)',
            '(var.route != "" && var.route != null)',
            'var.route == null || var.route == ""',
        ):
            with self.subTest(guard=guard):
                cases = "0 : 1" if "||" in guard else "1 : 0"
                body = (
                    'resource "alarm" "new" {\n'
                    f"  count = {guard} ? {cases}\n"
                    "  destination = var.route != null ? [var.route] : []\n}"
                )
                result = analyze(before, {**before, "b.tf": body})
                self.assertFalse(result["warnings"] or result["questions"])
                self.assertEqual(result["metrics"]["comparable"], 1)

    def test_each_site_has_an_identity_even_on_the_same_line(self):
        before = {"a.tf": 'output "old" { value = var.route != "" ? 1 : 0 }'}
        expr = "var.route != null ? 1 : 0"
        for fix_count in range(3):
            with self.subTest(fix_count=fix_count):
                values = f"[{expr}, {expr}]".replace(
                    "var.route != null", 'var.route != null && var.route != ""', fix_count
                )
                result = analyze(
                    before,
                    {**before, "b.tf": f"locals {{ first = 0 }}\nlocals {{ second = {values} }}"},
                )
                self.assertFalse(result["warnings"])
                self.assertEqual(len(result["questions"]), int(fix_count < 2))
                sites = [s for q in result["questions"] for s in q["sites"]]
                self.assertEqual(len({s["id"] for s in sites}), 2 - fix_count)

    def test_common_labels_are_not_dependency_evidence(self):
        def alarm(name, gate):
            return (
                f'resource "example" "{name}" {{\n'
                '  alarm_name = "${var.environment}-${var.project_name}"\n' + gate + "\n}\n"
            )

        old = {"a.tf": alarm("a", "count = 1") + alarm("b", "count = 1")}
        result = analyze(old, {**old, "new.tf": alarm("c", "")})
        self.assertFalse(result["warnings"] or result["notes"] or result["questions"])

    def test_new_consumers_do_not_create_a_precedent(self):
        old = {"a.tf": 'resource "bucket" "a" {}\nresource "bucket" "b" {}'}
        added = """
resource "bucket" "c" {}
resource "rule" "first" { source = bucket.a.id }
resource "rule" "second" { source = bucket.b.id }
"""
        result = analyze(old, {**old, "b.tf": added})
        self.assertFalse(result["warnings"] or result["notes"])

    def test_removing_guard_exposes_previously_unchanged_field(self):
        guard = 'count = var.path != "" ? 1 : 0'
        old = {
            "a.tf": 'output "old" { value = var.path != "" ? 1 : 0 }',
            "b.tf": 'resource "item" "example" {\n'
            + guard
            + "\n  target = var.path != null ? [var.path] : []\n}",
        }
        result = analyze(old, {**old, "b.tf": old["b.tf"].replace(guard, "")})
        self.assertEqual(result["metrics"]["sites"], 1)
        self.assertEqual(result["questions"][0]["sites"][0]["attribute"], "target")


if __name__ == "__main__":
    unittest.main(verbosity=2)
