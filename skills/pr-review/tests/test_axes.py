"""Exercise the eight independent review decisions and their links to real collector IDs."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_submit_finish import SubmissionFixture, cli
from prreview import axes, intake, prepare, results
from prreview.core import atomic, lines, load, Problem


def group(name):
    return dict(id=name, text="値の変換", refs=["repo/src/items.ts:2", "before/src/items.ts:2"])


def cells():
    return {a: dict(result="対象外", note=f"件数の加算で{a}の振る舞いには影響がない", refs=[1])
            for a in axes.AXES}


class AxisReview(SubmissionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.path = self.run_dir / "input/plan.json"
        plan = load(self.path)
        plan["impact"] = dict(groups=[group("G01"), group("G100")], counts=dict(rows=2))
        atomic(self.path, plan)

    def test_link_to_inner_line_and_additional_evidence(self):
        plan = load(self.path)
        plan["impact"]["groups"][0]["spans"] = {"repo/src/items.ts:2": 3}
        atomic(self.path, plan)
        entry = cells()
        for invalid in (["before/src/items.ts:3"], [1, "repo/src/items.ts:2"],
                        [1, "before/src/items.ts:12"], [1, "repo/../items.ts:1"]):
            entry["A"]["refs"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(Problem):
                intake.submit(self.run_dir, dict(axes={"G01": entry}))
        entry["A"]["refs"] = ["repo/src/items.ts:3", "before/src/items.ts:1"]
        self.submit(dict(self.payload, axes={"G01": entry, "G100": cells()}))
        data = results.build(self.run_dir)
        self.assertEqual(data["assessments"][0]["refs"], entry["A"]["refs"])
        self.assertIn("［1］2〜3", cli.send("context", self.key, "G01"))

    def test_independent_topics_reuse_and_missing_information(self):
        first, second = cells(), cells()
        first["A"] = dict(result="論点", note="二つの経路に同じ加算がある", refs=[1, 2],
                          topics=["count1", "相談1"])
        first["B"] = dict(result="未確認", note="旧形式の件数が不明", refs=[2])
        second["F"] = dict(result="論点", note="二重管理の加算", refs=[1], topics=["相談1"])
        p = dict(self.payload, axes={"G01": first}, consultations={"相談1": "件数の加算を一か所に寄せますか？"})
        self.assertIn("G100", self.submit(p, result=2))
        self.assertFalse(self.done.exists())
        self.assertIn("G100", cli.send("status", self.key))
        self.assertIn("旧形式", cli.send("context", self.key, "G01"))
        self.assertIn("G100", cli.send("context", self.key, "impact"))
        # A retry with a different payload ID can include a previously accepted, identical group.
        last = dict(axes={"G100": second, "G01": first})
        self.submit(last)
        self.submit(last)
        self.assertEqual(sum(len(w.get("axes", {})) for w in lines(self.run_dir / "work.jsonl")), 2)
        data = json.loads(cli.send("list", self.key, "--json"))
        self.assertEqual(len(data["assessments"]), 16)
        self.assertEqual(data["assessments"][0]["targets"], ["chat-1", "相談1"])
        self.assertEqual(data["consultations"][0]["sources"], ["G01A", "G100F"])
        self.assertEqual(data["assessments"][1]["refs"], ["before/src/items.ts:2"])
        self.assertEqual(data["impact"]["counts"], {"論点": 2, "未確認": 1, "対象外": 13})
        text = cli.send("list", self.key)
        for label in ("旧形式", "件数の加算を", "G100H", "G01F"):
            self.assertIn(label, text)
        rows = lines(self.run_dir / "work.jsonl")
        del rows[0]["axes"]["G01"]["A"]
        atomic(self.run_dir / "work.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
        with self.assertRaises(Problem):
            results.build(self.run_dir)

    def test_invalid_cells_and_orphans_are_never_committed(self):
        x = cells()
        missing = dict(x)
        del missing["H"]
        cases = [dict(axes={"G01": missing}), dict(axes={"G01": dict(x, I=x["A"])}),
                 dict(axes={"G02": x}), dict(axes={"G01": x}, consultations={"相談1": "根拠のない設計相談"}),
                 dict(consultations={"相談1": "根拠のない設計相談"})]
        for bad in (dict(refs=[True]), dict(refs=[]), dict(refs=[3]), dict(refs=[1, 1]),
                    dict(note="問題なし"), dict(result="論点"), dict(topics=["count1"]),
                    dict(result="論点", topics=["unknown"]), dict(result="論点", topics=["相談2"]),
                    dict(result="未確認", topics=["count1"]), dict(result="確認済み"), dict(extra=1)):
            cases.append(dict(axes={"G01": dict(x, A=dict(x["A"], **bad))}))
        for case in cases:
            with self.subTest(case=case), self.assertRaises(Problem):
                intake.submit(self.run_dir, dict(self.payload, **case))
            self.assertFalse(self.events.exists())
        self.assertFalse((self.run_dir / "work.jsonl").exists())

    def test_no_overwrite_no_worker_no_legacy_mixing(self):
        entry = dict(axes={"G01": cells()})
        with self.assertRaises(Problem):
            intake.submit(self.run_dir, entry, part="P1")
        intake.submit(self.run_dir, entry)
        revised = deepcopy(entry)
        revised["axes"]["G01"]["B"]["note"] = "別の理由に差し替え"
        with self.assertRaises(Problem):
            intake.submit(self.run_dir, revised)
        with self.assertRaises(Problem):
            axes.collect({}, [], set(), set(), entry)

    def test_consultation_only_and_no_finding_does_not_require_a_probe(self):
        a = cells()
        a["G"].update(result="論点", topics=["相談3"])
        self.submit(dict(about=cli.about(), checked=["P1", "P2"],
                         checks=[dict(id="問い1", result="未確認", note="入力の資料が不足")],
                         axes={"G01": a, "G100": cells()}, consultations={"相談3": "取得と描画を分けますか？"}))
        view = results.build(self.run_dir)
        self.assertEqual(view["counts"]["candidates"], 0)
        self.assertEqual(len(view["consultations"]), 1)


class Integration(unittest.TestCase):
    def test_frozen_start_through_verification_and_list(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        args = ("start", "--repo", cli.REPO, "--base", "HEAD~", "--title", "確認用",
                "--description", "項目の数をそのまま表示する。")
        plain = cli.send(*args).split()[0]
        brief = cli.send(*args, "--impact", "--brief")
        key = brief.split()[0]
        self.assertNotEqual(plain, key)
        self.assertIn("8観点", brief)
        self.assertIn(key, cli.send(*args, "--impact"))
        plan = load(cli.RUNS / key / "input/plan.json")
        submitted = {g["id"]: cells() for g in plan["impact"]["groups"]}
        first = next(g["id"] for g in plan["impact"]["groups"] if "repo/src/items.ts:2" in g["refs"])
        submitted[first]["A"].update(result="論点", refs=["repo/src/items.ts:2"],
                                     note="0件の場合だけ1を加算する", topics=["count1"])
        cli.send("submit", key, "--finish", stdin=dict(
            about=cli.about(), checked=[p["id"] for p in plan["packets"]], findings=[cli.finding()],
            checks=[dict(id=f"問い{i+1}", result="未確認", note="入力の資料不足")
                    for i in range(len(plan["questions"]))], axes=submitted))
        cli.confirm(key)
        data = json.loads(cli.send("list", key, "--json"))
        self.assertEqual(data["counts"]["confirmed"], 1)
        self.assertEqual(len(data["assessments"]), 8 * len(submitted))
        self.assertIn("掲載漏れ 0件", cli.send("list", key))


class Input(unittest.TestCase):
    def test_changed_lines_are_side_specific(self):
        files = prepare.numbered("diff --git a/a.ts b/a.ts\n@@ -4,2 +4,2 @@\n-x\n+y\n z\n"
                                 "@@ -12,1 +12,0 @@\n-b\n", ["a.ts"])
        items = axes.spec(Path.cwd(), files)["files"]
        self.assertEqual(items, [dict(path="a.ts", repo=[4], before=[4, 12])])

    def test_real_engine_uses_only_snapshot_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for side, value in (("repo", "n * 2"), ("before", "n")):
                atomic(root / side / "a.ts", f"export function twice(n: number) {{return {value}}}\n")
            files = prepare.numbered("diff --git a/a.ts b/a.ts\n@@ -1 +1 @@\n-x\n+y\n", ["a.ts"])
            view = axes.analyze(root, files)
            self.assertTrue(view["groups"])
            self.assertTrue(view["counts"]["rows"])
            self.assertEqual({f.name for f in root.iterdir()}, {"repo", "before"})
            self.assertNotIn(tmp, json.dumps(view))
            self.assertEqual(axes.analyze(root, [])["groups"], [])
            with patch.object(axes, "run_child", side_effect=Problem("解析失敗")):
                manual = axes.analyze(root, files)
            self.assertIn("解析失敗", manual["warning"])
            self.assertIsNone(manual["counts"]["rows"])
            self.assertEqual(manual["groups"][0]["refs"], ["repo/a.ts:1", "before/a.ts:1"])
            with patch.object(axes, "run_child", side_effect=AssertionError):
                self.assertIn("解析上限", axes.analyze(root, files, large=True)["warning"])


if __name__ == "__main__":
    unittest.main()
