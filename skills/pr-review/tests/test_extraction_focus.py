"""Offline checks for card views, question ownership and worker submissions."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ROOT))
from prreview import bundle, focus, graph, prepare
from prreview.core import Problem, atomic


class CardViews(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name)
        self.plan = dict(
            graph={},
            packets=[dict(id="P1", files=["src/a.ts", "a.ts"])],
            extraction=dict(cards=[
                dict(id="E1", file="src/a.ts", relatedFiles=["a.ts"]),
                dict(id="E2", file="a.ts"),
                dict(id="E3", file="src/新しい 入口.ts"),
            ]),
            questions=[
                dict(title="単独", fact="before/src/a.ts:1", ask="比較", sites=[dict(ref="repo/src/a.ts:2")]),
                dict(title="別の処理", fact="a.ts:10", ask="入力"),
                dict(title="複数", fact="repo/a.ts:1", ask="同じか", peers=["repo/src/a.ts:3-4"]),
                dict(title="不明", fact="repo/other/a.ts:1", ask="補足"),
                dict(title="横断", fact="repo/src/a.ts:1", ask="確認", trail=["参照 repo/other.ts:3"]),
                dict(title="空白", fact="repo/src/新しい 入口.ts:7", ask="入力"),
            ],
            claims=[], guide=dict(intro="規約", core=[], related=[]),
        )
        atomic(self.run / "input/plan.json", self.plan)
        atomic(self.run / "source.json", dict(title="例", warnings=[]))

    def test_compact_views(self):
        form = (ROOT.parent / "references/extract-submit.md").read_text(encoding="utf8").strip()
        with (patch.object(graph, "check_plan", create=True) as verify,
              patch.object(prepare, "context_text", side_effect=lambda run, topic, plan: topic)):
            blocks = bundle.initial(self.run)
            self.assertEqual([k for k, _ in blocks],
                             ["overview", "guide", "claims", "questions", "extract", "format"])
            self.assertEqual(blocks[-1][1], form)
            common = focus.render(self.run, None, 1, 9000)
            self.assertIn("問い3　複数", common)
            self.assertNotIn("問い1　単独", common)
            self.assertIn(form, common)
            first = focus.render(self.run, "E1", 1, 9000)
            self.assertIn("問い1　単独", first)
            self.assertNotIn("問い3　複数", first)
            self.assertIn("===== E1 =====", first)
            self.assertNotIn("===== E2 =====", first)
            self.assertEqual(verify.call_count, 3)
            with self.assertRaises(Problem):
                focus.render(self.run, "P1", 1, 9000)
        self.assertFalse((self.run / "work.jsonl").exists())

    def test_related_uses_full_plan_on_request(self):
        link = dict(packet="P1", file="src/a.ts", line=2, path="lib.ts", kind="usage",
                    start=1, end=3, anchor=2)
        full = dict(packets=self.plan["packets"], related=[link])
        with patch.object(graph, "expand", create=True, return_value=full) as expand:
            page = bundle.related_page(self.run, "P1", True, 1, 9000)
            self.assertIn("repo/lib.ts:1-3", page)
            expand.assert_called_once_with(self.run)

    def test_routing(self):
        slots = focus.routing(self.plan)
        self.assertEqual({key: slot["checks"] for key, slot in slots.items()},
                         {None: [2, 3, 4], "E1": [0], "E2": [1], "E3": [5]})

    def test_part(self):
        def payload():
            return dict(reviews={"E1": dict(result="論点", note="差が出る", topics=["item"])},
                        findings=[dict(key="item")], checks=[dict(id="問い1", findings=["item"])])

        for change in [
            dict(reviews={}), dict(reviews={"E2": {}}), dict(reviews={"E1": {}, "E2": {}}),
            dict(reviews={"E1": dict(topics=["E2-item"])}), dict(checked=["P1"]),
            dict(checks=[dict(id="問い2")]), dict(checks=[dict(id="問い1", findings=["unknown"])]),
            dict(consultations={}), dict(about={}), dict(findings=[dict(key="item", replace=True)]),
        ]:
            with self.subTest(change=change), self.assertRaises(Problem):
                focus.validate_part(self.run, "E1", {**payload(), **change})
        with self.assertRaises(Problem):
            focus.validate_part(self.run, "P1", dict(checked=["P1"]))
        row = payload()
        focus.validate_part(self.run, "E1", row)
        self.assertEqual(row["findings"][0]["key"], "E1-item")
        self.assertEqual(row["checks"][0]["findings"], ["E1-item"])
        self.assertEqual(row["reviews"]["E1"]["topics"], ["E1-item"])


if __name__ == "__main__":
    unittest.main()
