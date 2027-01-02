"""Synthetic DRY comparisons belong to changed sites, without adding review items."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from prreview import change_ranges, dry_shapes, extraction, graph, graph_projection, nine, prepare
from prreview.core import Problem, atomic, digest


def site(file, line, touched):
    return {"file": file, "line": line, "last": line, "touched": touched, "def": False, "domain": "main"}


def shape(number, example, sites):
    return {"id": number, "kind": "type", "weight": 6, "example": example, "class": "main",
            "prior": sum(not s["touched"] for s in sites), "sites": sites}


class DryShapeGraph(unittest.TestCase):
    def test_unavailable_scan_is_not_a_clean_scan(self):
        plan = dict(impact={}, warnings=[])
        changes = [dict(file="helper.ts", ranges=[dict(side="repo", start=1, end=1)])]
        with patch.object(dry_shapes, "run_child", side_effect=Problem("offline")):
            dry_shapes.analyze(ROOT, changes, plan)
        self.assertNotIn("dryShapes", plan["impact"])
        self.assertIn("未完了", plan["warnings"][0])

    def test_all_locations_are_linked_even_outside_the_diff(self):
        sites = [site("new.ts", 4, True), site("other.ts", 8, False), site("other.ts", 13, False)]
        plan = dict(files=[dict(file="new.ts")], impact=dict(dryShapes=[shape(1, "Record<string, number>", sites)]))
        _, repo = graph_projection.project(plan, {})
        self.assertEqual(graph_projection.recover(repo), (plan, {}))
        node = "review_shape/plan/impact/dryShapes/0"
        self.assertEqual({dst for src, rel, dst in repo.rels if src == node and rel == "REVIEW_SITE"},
                         {"review_line/repo/new.ts:4", "review_line/repo/other.ts:8", "review_line/repo/other.ts:13"})
        self.assertIn((node, "REVIEW_FILE", "review_file/plan/files/0"), repo.rels)

    @unittest.skipUnless((ROOT / ".deps/graph-python/ladybug/__init__.py").is_file(),
                         "Install optional graph dependencies")
    def test_assign_touched_sites_and_reopen_all_peers(self):
        # lib.ts changes elsewhere. Both existing sites belong in the ledger.
        patch = """diff --git a/left.ts b/left.ts
@@ -2,0 +3,2 @@
+let data: Record<string, number>
+let flags: Record<string, boolean>
diff --git a/right.ts b/right.ts
@@ -6,0 +7 @@
+let flags: Record<string, boolean>
diff --git a/lib.ts b/lib.ts
@@ -1,0 +2 @@
+export const size = 2
"""
        paths = ["left.ts", "right.ts", "lib.ts"]
        files = prepare.numbered(patch, paths)
        shapes = [
            shape(1, "Record<string, number>", [site("lib.ts", 21, False), site("left.ts", 3, True),
                                                site("lib.ts", 28, False)]),
            shape(2, "Record<string, boolean>", [site("left.ts", 4, True), site("right.ts", 7, True)]),
        ]
        plan = dict(files=[dict(file=f, added=a, deleted=d) for f, a, d, *_ in files],
                    impact=dict(dryShapes=shapes), questions=[])
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            root = run / "input"
            atomic(root / "meta.json", dict(changed=paths))
            atomic(root / "diff.patch", patch)
            out = graph.build(root, plan, {}, change_ranges.ranges(files), delivery="ordered")
            atomic(root / "plan.json", out)
            atomic(run / "source.json", dict(graph_sha256=digest((root / graph.DB).read_bytes())))
            full = graph.expand(run)

        ex = out["extraction"]
        self.assertEqual(ex["coverage"]["dryShapes"], 2)
        self.assertEqual(ex["coverage"]["unassigned"], 0)
        self.assertEqual(out["questions"], [])
        self.assertEqual(ex["coverage"]["questions"], 0)
        self.assertEqual(nine.items(out), ["E1", "E2", "E3"])
        self.assertEqual(ex["coverage"]["viewCount"], 3 * 10)
        left, right, lib = (extraction.text(ex, key) for key in ("E1", "E2", "E3"))
        for token in ("Z1", "lib.ts:21", "Z2", "right.ts:7"):
            self.assertIn(token, left)
        self.assertIn("Z2", right)
        self.assertIn("left.ts:4", right)
        self.assertNotIn("構造の対応なし", left)
        self.assertNotIn("Z1", right)
        self.assertNotRegex(lib, r"Z\d+")

        self.assertEqual(full["impact"]["dryShapes"], shapes)
        self.assertEqual({key: row["dryShapes"] for key, row in full["extraction"]["ledger"].items()},
                         {"E1": ["Z1", "Z2"], "E2": ["Z2"], "E3": [], "common": []})
        ledger = extraction.ledger_text(full)
        for group in shapes:
            self.assertIn(f"Z{group['id']}", ledger)
            for pos in group["sites"]:
                self.assertIn(f"{pos['file']}:{pos['line']}", ledger)

    def test_legacy_card_and_ledger_need_no_shape_fields(self):
        card = dict(id="E1", file="old.ts", questions=[], ranges=[], gaps=[],
                    names=[], operations=[], flows=[], conditions=[], outcomes=[], tests=[], peers=[],
                    counts=dict(groups=1, comparisons=0, references=0, gaps=0))
        ex = dict(cards=[card], ledger={"E1": dict(groups=["G1"])})
        self.assertIn("old.ts", extraction.text(ex, "E1"))
        self.assertIn("G1", extraction.ledger_text(dict(extraction=ex, impact={})))


if __name__ == "__main__":
    unittest.main()
