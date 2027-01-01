"""Exercise the JSX index, sealed per-comparison decisions and backwards compatibility."""

from copy import deepcopy
import json
from pathlib import Path
import re
import unittest

from test_submit_finish import SubmissionFixture, cli
from prreview import axes, intake, jsx_index, prepare, results
from prreview.core import Problem, atomic, lines, load


def miniature():
    nodes = {side: dict(side=side, path="src/items.ts", tag="Item", line=2, column=3)
             for side in ("before", "repo")}
    base = dict(a="repo", b="before", routes=[], proof=[])
    return dict(
        entries=[dict(id="I01", root="repo", groups=["J001"])],
        groups=[dict(id="J001", roots=["repo", "before"], entry="I01", comparisons=["R001", "R002"])],
        comparisons=[dict(base, id="R001"), dict(base, id="R002")],
        references=[dict(base, id="V001", thin="noAnchor", tie=True)],
        nodes=nodes, counts=dict(entries=1, comparisons=2, groups=1, references=1),
    )


def decision(**overrides):
    return {**dict(result="対象外", note="両側で同じ値をそのまま渡す"), **overrides}


class Ledger(SubmissionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.path = self.run_dir / "input/plan.json"
        plan = load(self.path)
        plan["impact"] = dict(groups=[], counts={"rows": 0}, jsx=miniature())
        atomic(self.path, plan)

    def test_idempotent_split_submission_and_signed_inventory(self):
        first = dict(self.payload, comparisons={"R001": decision(result="未確認", note="呼び元が収録外")})
        self.assertIn("R002", self.submit(first, result=2))
        self.assertEqual(intake.current(self.run_dir)["comparisons"], ["R002"])
        self.assertIn("判定済み", cli.send("context", self.key, "R001"))
        self.assertIn("未判定の比較", cli.send("status", self.key))
        self.assertFalse(self.done.exists())
        self.assertIn("手掛かり", cli.send("context", self.key, "references"))
        self.assertIn("同点", cli.send("context", self.key, "V001"))
        last = dict(comparisons=dict(**first["comparisons"],
                                     R002=decision(result="論点", note="値の補正が二重", topics=["count1", "相談1"])),
                    consultations={"相談1": "件数の補正を一か所に寄せますか？"})
        self.submit(last)
        self.submit(last)
        self.assertEqual(sum(len(r["comparisons"]) for r in lines(self.run_dir / "work.jsonl")), 2)
        report = json.loads(cli.send("list", self.key, "--json"))
        self.assertEqual(report["consultations"][0]["sources"], ["R002"])
        self.assertEqual(report["comparisons"][1]["targets"], ["chat-1", "相談1"])
        self.assertEqual(report["comparisons"][0]["refs"], ["repo/src/items.ts:2", "before/src/items.ts:2"])
        text = cli.send("list", self.key)
        for marker in ("呼び元が収録外", "値の補正が二重", "V001", "R001", "掲載漏れ 0件"):
            self.assertIn(marker, text)
        rows = lines(self.run_dir / "work.jsonl")
        del rows[0]["comparisons"]["R001"]
        atomic(self.run_dir / "work.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
        with self.assertRaises(Problem):
            results.build(self.run_dir)

    def test_atomic_rejection(self):
        for data in ([], {}, {"V001": decision()}, {"R100": decision()}, {"R001": None},
                     {"R001": decision(note="問題なし")}, {"R001": decision(topics=["相談1"])},
                     {"R001": decision(result="論点", topics=["unknown"])},
                     {"R001": decision(result="対象外", refs=["outside"])},
                     {"R001": decision(result="確認済み")}):
            with self.subTest(data=data), self.assertRaises(Problem):
                intake.submit(self.run_dir, dict(self.payload, comparisons=data))
            self.assertFalse(self.events.exists())
        payload = dict(comparisons={"R001": decision()})
        with self.assertRaises(Problem):
            intake.submit(self.run_dir, payload, part="P1")
        with self.assertRaises(Problem):
            intake.submit(self.run_dir, dict(payload, consultations={"相談1": "未使用の相談"}))
        intake.submit(self.run_dir, payload)
        other = deepcopy(payload)
        other["comparisons"]["R001"]["note"] = "別の理由に置き換える"
        with self.assertRaises(Problem):
            intake.submit(self.run_dir, other)
        with self.assertRaises(Problem):
            axes.collect({}, [], set(), set(), payload)

    def test_every_entry_has_a_location_and_pagination_is_lossless(self):
        index = miniature()
        index["nodes"]["repo"]["path"] = "../before/src/items.ts"
        with self.assertRaises(Problem):
            jsx_index.context(self.run_dir, index, "I01")
        for key in ("I00", "R003", "V002"):
            with self.assertRaises(Problem):
                prepare.context_text(self.run_dir, key)
        atomic(self.run_dir / "input/repo/src/items.ts", "x\n" + "字" * 31000 + "\n")
        doc = prepare.context_text(self.run_dir, "I01")
        pages = [prepare.context(self.run_dir, "I01", i) for i in range(1, 4)]
        self.assertEqual("".join(s.split("\n【続きあり")[0] for s in pages), doc)


class EndToEnd(unittest.TestCase):
    def test_start_frozen_sources_submit_and_resume(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        folder = cli.REPO / "screen"
        folder.mkdir()
        (folder / "fields.tsx").write_text(
            "export const Input = ({edit}) => <button onClick={edit}/>\n"
            "export const Label = ({reset, children}) => <div><a onClick={()=>reset(null)} />{children}</div>\n")
        code = ('import {Input, Label} from "./fields"\n'
                'const write = n => save(n)\n'
                'export const Page = () => <Label reset={write}>\n'
                ' <Input edit={write} />\n'
                '</Label>\n')
        for filename in ("unchanged.tsx", "first.tsx", "second.tsx"):
            (folder / filename).write_text(code)
        cli.git("add", "--", "screen")
        cli.git("commit", "-qm", "fixture controls")
        for filename in ("first.tsx", "second.tsx"):
            (folder / filename).write_text(code.replace("edit={write}", "edit={x => write(x)}"))
        cli.git("add", "--", "screen")
        cli.git("commit", "-qm", "fixture callback")
        before = cli.git("status", "--porcelain")
        args = ("start", "--repo", cli.REPO, "--base", "HEAD~", "--impact")
        brief = cli.send(*args, "--brief")
        run = brief.split()[0]
        self.assertIn("JSX の比較目次", brief)
        self.assertIn(run, cli.send(*args))
        plan = load(cli.RUNS / run / "input/plan.json")
        index = plan["impact"]["jsx"]
        self.assertEqual(len(index["entries"]), 2)
        self.assertTrue(index["comparisons"])
        expected = [v["id"] for v in index["comparisons"]]
        overview = cli.send("context", run, "index")
        self.assertCountEqual(re.findall(r"\bR[0-9]+\b", overview), expected)
        self.assertIn("詳細は I01", overview)
        self.assertIn("JSX の比較目次", cli.send("focus", run))
        docs = "\n".join(cli.send("context", run, e["id"]) for e in index["entries"])
        self.assertCountEqual(re.findall(r"^(R[0-9]+)　", docs, re.M), expected)
        self.assertIn("reset(null)", docs)
        self.assertIn("before/screen/unchanged.tsx", docs)
        self.assertIn("repo/screen/first.tsx", docs)
        payload = dict(about=cli.about(), checked=[p["id"] for p in plan["packets"]],
                       checks=[dict(id=f"問い{i+1}", result="未確認", note="実行環境に関する資料不足")
                               for i in range(len(plan["questions"]))],
                       axes={g["id"]: {axis: decision(refs=[1]) for axis in axes.AXES}
                             for g in plan["impact"]["groups"]})
        self.assertIn("未判定の比較", cli.send("submit", run, "--finish", stdin=payload, result=2))
        cli.send("submit", run, "--finish", stdin=dict(comparisons={r: decision() for r in expected}))
        view = json.loads(cli.send("list", run, "--json"))
        self.assertEqual(view, json.loads(cli.send("resume", run, "--json")))
        self.assertEqual([r["id"] for r in view["comparisons"]], expected)
        self.assertEqual(len(view["references"]), len(index["references"]))
        self.assertIn("掲載漏れ 0件", cli.send("list", run))
        self.assertEqual(before, cli.git("status", "--porcelain"))


if __name__ == "__main__":
    unittest.main()
