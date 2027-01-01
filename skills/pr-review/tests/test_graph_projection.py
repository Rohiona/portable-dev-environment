"""Synthetic review input. The projection has no database or scanner dependency."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview.graph_projection import MAX_RELATIONSHIPS, V1_KINDS, V1_RELATIONS, project, recover


def facts(steps=1):
    ref = '["example.ts@5","key"]'
    site = dict(file="example.ts", line=2, end=4, changed=True)
    point = dict(id=0, kind="switch", site=site, touched=True, root=ref, origins=[ref],
                 values={'"z"': "0", '"a"': "1"})
    route = dict(start=0, end=1, label='"z"', binding=ref, fields=[], fallback="0", outputs=["1", None],
                 steps=[dict(kind="operation", at=site)] * steps)
    return dict(points=[point, dict(point, id=1)], routes=[route],
                sources={ref: dict(site=site, base="input", fields=["key"])})


def impact():
    groups = [dict(id=f"G{i}", tag="direct", refs=["repo/example.ts:1"],
                   spans={"repo/example.ts:1": end}, text="根拠") for i, end in enumerate((8, 5, 5), 1)]
    rows = [dict(pos=i, group=f"G{i}", kind="jsx", target="component", at="repo/example.ts:2",
                 side="repo", tag="direct", unit=i, detail="引数", path=[i]) for i in (2, 3)]
    stages = dict(vertical=[dict(id="V1", members=[2, 3], edges=[dict(a=2, b=3, why="flow")])])
    return dict(groups=groups, rows=rows, stages=stages, also=[dict(a=2, b=3, groups=["G2", "G3"])],
                gaps=[dict(group="G2", reason="未解決", ref="repo/example.ts:8"),
                      dict(group=None, reason="上限", ref=None, count=5)])


def jsx():
    nodes = {k: dict(tag="Item", side="repo", path="example.ts", line=i, openEndLine=i)
             for i, k in enumerate("abcde", 1)}
    nodes["b"].update(parent="a", single=True)
    nodes["d"].update(parent="c", single=False)
    route = dict(q="q0", c="q1", channel="change", rank=1, tieStart=1, tieEnd=1)
    return dict(nodes=nodes, entries=[dict(id="I1", root="a", groups=["J1"])],
                groups=[dict(id="J1", roots=["a", "c"], comparisons=["R1", "R2"], entry="I1")],
                comparisons=[dict(id="R1", a="b", b="d", routes=[route], proof=[]),
                             dict(id="R2", a="a", b="c", routes=[], proof=[dict(source="R1", left={}, right={})])],
                references=[dict(id="V1", a="b", b="c", routes=[dict(route, rank=5, tieEnd=6)],
                                 tie=True, thin="static")],
                unpaired=["q2"], locations=dict(q0="b", q1="d", q2="e"))


class Projection(unittest.TestCase):
    def test_prior_edges_and_minimal_spans_survive(self):
        plan = dict(impact=dict(impact(), jsx=jsx()))
        before, repo = project(plan, dict(before=facts(), repo=facts()))
        self.assertEqual((before.rev, repo.rev), ("before", "repo"))
        self.assertIn(("decision/0", "LOCATED_AT", "line/before/example.ts:2"), before.rels)
        self.assertNotIn("group/G2", before.vertices)
        self.assertEqual({k for k, _ in repo.vertices.values() if not k.startswith("review_")}, V1_KINDS)
        self.assertEqual({r for _, r, _ in repo.rels if not r.startswith("REVIEW_")}, V1_RELATIONS)
        self.assertEqual(len(V1_RELATIONS), 19)
        self.assertEqual({a for a, r, b in repo.rels if r == "CONTAINS_DECISION" and b == "decision/0"},
                         {"group/G2", "group/G3"})
        self.assertIn(("transfer/2", "ON_TAG", "jsx/b"), repo.rels)
        self.assertEqual(repo.vertices["comparison/V1"], ("comparison", {"routes": ["change"]}))
        self.assertNotIn(("index/I1", "LISTS", "comparison/V1"), repo.rels)
        self.assertEqual(repo.vertices["call/0"][1], dict(fields=[], outputs=["1", None], fallback="0"))
        self.assertNotIn("expression/None", repo.vertices)
        ref, = facts()["sources"]
        for graph in (before, repo):
            self.assertIn(("input/" + ref, "REVIEW_ORIGIN", "review_source/" + ref), graph.rels)
            self.assertEqual(graph.vertices["review_source/" + ref][1], facts()["sources"][ref])

    def test_supplemental_records_are_addressable(self):
        plan = dict(impact=dict(impact(), jsx=jsx()))
        _, repo = project(plan, {})
        self.assertEqual(recover(repo), (plan, {}))
        self.assertIn(("comparison/R2", "REVIEW_PROOF", "review_proof/R2/0"), repo.rels)
        self.assertIn(("review_proof/R2/0", "REVIEW_PARENT_OF", "comparison/R1"), repo.rels)
        self.assertIn(("comparison/V1", "REVIEW_ROUTE", "review_route/V1/0"), repo.rels)
        self.assertEqual(repo.vertices["review_route/V1/0"][1]["value"]["tieEnd"], 6)
        self.assertIn(("index/I1", "REVIEW_HEADING", "review_heading/plan/impact/jsx/groups/0"), repo.rels)
        self.assertIn(("review_unpaired/plan/impact/jsx/unpaired/0", "REVIEW_SITE", "jsx/e"), repo.rels)
        self.assertIn(("review_stage/plan/impact/stages/vertical/0", "REVIEW_MEMBER", "transfer/3"), repo.rels)
        self.assertIn(("group/G2", "REVIEW_MEMBER", "review_gap/plan/impact/gaps/0"), repo.rels)
        self.assertEqual(repo.vertices["review_transfer/plan/impact/rows/0"][1]["value"]["path"], [2])

    def test_questions_packets_and_sections_keep_order_empty_values_and_duplicate_rows(self):
        plan = dict(packets=[dict(id="P1", files=["a.ts"])], files=[dict(file="a.ts")], warnings=["x", "x"],
                    questions=[dict(category="ts-guard", sites=[dict(ref="repo/a.ts:3")], differing=[0, None]),
                               dict(trace=[dict(sliceId="S1")])], ts_guards=dict(sites=1, questions=1),
                    slices=[dict(id="S1", ref="repo/a.ts:4", routes=[], gaps=["不明"])],
                    related=[dict(packet="P1")], extra={"~": [], "/": {}}, notes=[])
        artifacts = {"dry.json": dict(status="checked", issues=[{"a": None}, {"a": None}]),
                     "a/b": {}, "a~1b": [1, 2], "a": {"b": True}, "optional": None}
        _, repo = project(plan, {}, artifacts)
        self.assertIn(("review_question/plan/questions/1", "REVIEW_SLICE", "review_slice/plan/slices/0"), repo.rels)
        self.assertIn(("review_packet/plan/packets/0", "REVIEW_FILE", "review_file/plan/files/0"), repo.rels)
        self.assertIn(("review_question/plan/questions/0", "REVIEW_SITE", "review_line/repo/a.ts:3"), repo.rels)
        repo.vertices = json.loads(json.dumps(dict(reversed(repo.vertices.items()))))
        self.assertEqual(json.dumps(recover(repo)), json.dumps([plan, artifacts]))
        repo.rels.remove(("review_section/plan/questions", "REVIEW_ITEM", "review_question/plan/questions/0"))
        with self.assertRaises(ValueError):
            recover(repo)

    def test_manual_or_absent_impact_does_not_invent_transfers(self):
        for plan in ({}, dict(impact=dict(groups=[], gaps=[], counts={"rows": None}, warning="manual"))):
            _, repo = project(plan, {})
            self.assertEqual(recover(repo), (plan, {}))
            self.assertFalse(any(k in V1_KINDS for k, _ in repo.vertices.values()))

    def test_inclusive_bound_and_invalid_facts(self):
        _, repo = project({}, dict(repo=facts(MAX_RELATIONSHIPS - 1)))
        self.assertEqual(sum(r == "DEPENDS_ON" for _, r, _ in repo.rels), MAX_RELATIONSHIPS)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            project({}, dict(before=facts(MAX_RELATIONSHIPS)))
        duplicate = facts()
        duplicate["points"][1]["id"] = 0
        with self.assertRaisesRegex(ValueError, "duplicate"):
            project({}, dict(repo=duplicate))
        broken = impact()
        broken["rows"][0]["group"] = "G99"
        with self.assertRaises(ValueError):
            project(dict(impact=broken), {})


if __name__ == "__main__":
    unittest.main()
