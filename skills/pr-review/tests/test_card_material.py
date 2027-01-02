"""Only the compact graph's selected evidence is compulsory; expand all DRY sites."""

from collections import defaultdict
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import card_material, contract_graph, extraction, graph_projection
from prreview.core import Problem


class Material(unittest.TestCase):
    def setUp(self):
        self.card = dict(id="E2", file="src/main.ts", ranges=[dict(side="repo", start=3, end=8)])
        self.full = dict(impact={}, extraction=dict(ledger={"E2": {}}))
        self.read = []

    def excerpt(self, ref):
        self.read.append(ref)
        return "body" if "missing" not in ref else ""

    def collect(self):
        return card_material.groups(self.full, self.card, self.excerpt)

    def test_operations_and_both_destinations_follow_the_original_edges(self):
        s = "repo/src/main.ts:3"
        points = [s, "repo/src/main.ts:7", "before/src/sibling.ts:2", "repo/src/main.ts:91"]
        rows = [dict(pos=i, group=f"G0{i}", kind="call", tag="direct", target=label, at=point)
                for i, (label, point) in enumerate(zip(["read", "apply", "save", "unused"], points), 1)]
        groups = [dict(id=r["group"], tag="direct", refs=[r["at"]]) for r in rows]
        self.full["impact"] = dict(rows=rows, groups=groups, also=[
            dict(a=1, b=i, groups=["G01",f"G0{i}"]) for i in range(2,5)])
        g = graph_projection.Graph("repo")
        g.impact(self.full["impact"])
        idx = contract_graph.Index(g)
        idx.anchored = defaultdict(list)
        self.card.update(extraction._signals(idx, {"group/G01"}, self.card["file"], {"line/"+s}))
        self.assertEqual(len(self.card["flows"]), 2)
        result, = self.collect()
        self.assertEqual(result[0], "flow")
        self.assertEqual(len(result[2]), 3)
        for signal in self.card["flows"] + self.card["operations"]:
            self.assertTrue(any(signal in p for p in result[2]))
        self.assertEqual(set(self.read), set(points[:3]))

    def test_only_the_selected_jsx_pair_and_its_opening_range(self):
        nodes = dict(a=dict(path="src/main.ts",side="repo",line=4,openEndLine=6),
                     b=dict(path="other file.tsx",side="before",line=12),
                     c=dict(path="other.tsx",side="repo",line=2))
        self.full["impact"]["jsx"] = dict(nodes=nodes, comparisons=[
            dict(id="R001",a="a",b="b"), dict(id="R002",a="a",b="c")])
        self.card["peers"] = ["R001 Panel before/other file.tsx:12"]
        result, = self.collect()
        self.assertEqual(result[0],"peer")
        self.assertEqual(self.read, ["repo/src/main.ts:4-6","before/other file.tsx:12"])

    def test_conditions_do_not_expand_text_that_looks_like_a_location(self):
        self.card.update(conditions=['-31 value !== "repo/fake.ts:36"'], outcomes=["+8 null"])
        result, = self.collect()
        self.assertEqual(result[0],"decision")
        self.assertEqual(self.read,["before/src/main.ts:31","repo/src/main.ts:8"])
        self.assertIn("repo/fake.ts:36", result[2][0])

    def test_declarations_and_test_references_are_anchored_to_the_card(self):
        self.card.update(names=["build"],tests=["format に1か所から"])
        self.full["graph"] = dict(contracts=dict(repo=dict(tests=dict(subjects=[
            dict(name="build",declaration=dict(file="src/main.ts",line=n)) for n in [5,89]])),
            origins=dict(repo=[dict(name="format",call=dict(file="src/main.ts",line=6),
                                      declaration=dict(file="src/format.ts",line=9),
                                      assertions=[dict(site=dict(file="src/main.ts",line=8))])])))
        result, = self.collect()
        self.assertEqual(len(result[2]),2)
        self.assertEqual(self.read,["repo/src/main.ts:5","repo/src/main.ts:6",
                                    "repo/src/format.ts:9","repo/src/main.ts:8"])

    def test_ledger_keeps_all_dry_sites_and_reports_a_missing_excerpt(self):
        def site(file, n, column=1):
            return dict(file=file, line=n, last=n+1, column=column, touched=file=="src/main.ts")

        def shape(n, sites):
            return {"id":n, "kind":"type", "class":"main", "prior":0, "sites":sites, "example":"Row"}
        self.full["impact"]["dryShapes"] = [
            shape(5,[site("other.ts",7),site("other.ts",19)]),
            shape(8,[site("src/main.ts",3),site("src/main.ts",3,9),site("missing.ts",4)])]
        self.full["extraction"]["ledger"]["E2"]["dryShapes"]=["Z8"]
        result, = self.collect()
        self.assertEqual(result[0],"dry")
        self.assertIn("Z8",result[1])
        self.assertEqual(len(result[2]),3)
        self.assertIn("9列",result[2][1])
        self.assertIn("原文未確認",result[2][2])
        self.assertEqual(set(self.read),{"repo/src/main.ts:3-4","repo/missing.ts:4-5"})
        self.full["extraction"]["ledger"]["E2"]["dryShapes"]=[]
        with self.assertRaises(Problem):
            self.collect()

    def test_empty_card(self):
        self.assertEqual(self.collect(), [])


if __name__ == "__main__":
    unittest.main()
