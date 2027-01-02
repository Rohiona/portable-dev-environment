"""No live repository. Test the real database in a child interpreter if installed."""

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_cli as cli
from nine_fixture import views
from prreview import graph, bundle, focus
from prreview.core import Problem, atomic, digest, lines, load


class Offline(unittest.TestCase):
    def test_opt_in_is_explicit_and_cannot_silently_skip_a_missing_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, PR_REVIEW_GRAPH_PYTHON="local-script"):
                with self.assertRaisesRegex(Problem, "graph-setup"):
                    graph.build(root, {"impact": {}, "questions": []}, {})
                self.assertFalse((root / graph.DB).exists())
            with self.assertRaisesRegex(Problem, "未完了"):
                graph.build(root, {"impact": {"warning": "manual"}}, {})


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "install the pinned optional graph runtime with scripts/install_graph.py")
class GraphIntegration(unittest.TestCase):
    def test_type_in_unchanged_file_is_on_the_changed_card(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        src = cli.REPO / "src"
        (src / "old.ts").write_text("interface Panel { bins: Record<string, Array<number | null>> }\n")
        cli.git("add", "--", "src/old.ts")
        cli.git("commit", "-q", "-m", "original model")
        (src / "new.ts").write_text("export type Bins = Record<string, Array<number | null>>\n")
        cli.git("add", "--", "src/new.ts")
        cli.git("commit", "-q", "-m", "added type")
        opening = cli.send("start", "--repo", cli.REPO, "--base", "HEAD~", "--graph", "--brief")
        key = opening.split()[0]
        turn = opening.split("受付符号 ")[-1][:16]
        card = cli.send("submit", key, stdin=dict(turn=turn, about=dict(change="型定義の追加。", know=[])))
        self.assertIn("今回の対象 E1", card)
        for text in ("Z1", "1→2か所", "repo/src/old.ts:1", "interface Panel", "export type Bins"):
            self.assertIn(text, card)
        self.assertIn("repo/src/old.ts:1", cli.send("context", key, "dry"))
        self.assertIn("repo/src/new.ts:1", cli.send("context", key, "ledger"))
        plan = load(cli.RUNS / key / "input/plan.json")
        self.assertEqual(plan["extraction"]["coverage"]["dryShapes"], 1)
        self.assertEqual(plan["extraction"]["coverage"]["viewCount"], 10)
        self.assertNotIn("impact", plan)

    def test_empty_input_quoted_text_and_tampering(self):
        with tempfile.TemporaryDirectory(prefix="pr-' graph ") as tmp:
            run = Path(tmp)
            root = run / "input"
            root.mkdir()
            atomic(root / "ci.json", dict(note="π,\r\n'\"\\＼語"))
            plan = graph.build(root, dict(impact={"groups": []}, questions=[], warnings=[]), {})
            self.assertFalse(plan["questions"])
            atomic(root / "plan.json", plan)
            file = root / graph.DB
            atomic(run / "source.json", {"graph_sha256": digest(file.read_bytes())})
            self.assertEqual(graph.verify(run)["revisions"], plan["graph"]["revisions"])
            plan["warnings"].append("modified")
            atomic(root / "plan.json", plan)
            with self.assertRaisesRegex(Problem, "再生成"):
                graph.verify(run)
            atomic(root / "ci.json", {})
            with self.assertRaisesRegex(Problem, "入力の解析資料"):
                graph.verify(run)
            file.write_bytes(b"not a database")
            with self.assertRaisesRegex(Problem, "保存時"):
                graph.verify(run)

    def test_join_roundtrip_new_question_and_legacy_identity(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        (cli.REPO / "src" / "choices.ts").write_text("""
function choose({kind}: {kind: string}) {
  switch (kind) {
    case 'cold': return { n: 1 }
    case 'warm': return { n: 2 }
    default: return { n: 0 }
  }
}
export function run(row: {kind: string}) {
  const {n: chosen} = choose(row)
  if (row.kind === 'cold') return chosen + 1
  if (row.kind === 'warm') return chosen + 2
  return -1
}
""")
        cli.git("add", "--", "src/choices.ts")
        cli.git("commit", "-q", "-m", "multiple choices")
        args = ("start", "--repo", cli.REPO, "--base", "HEAD~")
        old = cli.send(*args, "--impact", "--brief").split()[0]
        self.assertIn("グラフがありません", cli.send("graph", old, result=2))
        brief = cli.send(*args, "--graph", "--focus")
        key = brief.split()[0]
        self.assertNotEqual(old, key)
        self.assertIn("LadybugDB", brief)
        self.assertIn("10観点", brief)
        self.assertIn("J アクセシビリティ", cli.send("focus", key, "E1"))
        self.assertIn(key, cli.send(*args, "--graph", "--focus"))
        self.assertIn(old, cli.send(*args, "--impact"))
        run = cli.RUNS / key
        plan = load(run / "input/plan.json")
        before = load(cli.RUNS / old / "input/plan.json")
        self.assertNotIn("impact", plan)
        full = graph.expand(run)
        scan = full["impact"]["dryScan"]
        self.assertGreater(scan["counts"]["repo"], 0)
        self.assertEqual(scan["errors"], [])
        self.assertEqual(full["impact"], dict(before["impact"], dryShapes=[], dryScan=scan))
        self.assertNotIn("ledger", plan["extraction"])
        self.assertEqual(full["extraction"]["coverage"]["groups"], len(before["impact"]["groups"]))
        self.assertNotIn("related", plan)
        self.assertEqual(full["related"],before["related"])
        self.assertFalse(set(k for k,v in bundle.initial(run)) & {"P1","impact","index","units"})
        self.assertIn("extract",dict(bundle.initial(run)))
        self.assertIn("E1",cli.send("context",key,"extract"))
        self.assertIn("E1",cli.send("context",key,"ledger"))
        self.assertIn("choices.ts",cli.send("context",key,"P1"))
        self.assertIn("choices.ts",cli.send("context",key,"G01"))
        self.assertIn("reviews",cli.send("format",key))
        self.assertRegex(cli.send("format", key), r"\bviews\b")
        self.assertIn("checked",cli.send("format",old))
        self.assertEqual(plan["questions"][:-1], before["questions"])
        self.assertEqual(plan["questions"][-1]["kind"], "共通入力")
        self.assertIn("同じ入力", cli.send("context", key, "questions"))
        self.assertIn("共通入力の分岐の問い1件", cli.send("context", key, "graph"))
        data = json.loads(cli.send("graph", key, "--json"))
        self.assertEqual(data, full["graph"])
        self.assertEqual(len(data["cases"]["repo"]["hits"]), 2)
        self.assertFalse(data["cases"]["before"]["hits"])
        wanted = load(run / "review/chat/want.json")
        self.assertEqual(wanted, [f"問い{i+1}" for i in range(len(plan["questions"]))])
        cli.send("submit",key,"--finish",stdin={"checked":["P1"]},result=2)
        slots = focus.routing(plan)
        self.assertIn(len(wanted) - 1, slots["E1"]["checks"])

        def answers(owner):
            ids = [wanted[i] for i in slots[owner]["checks"]]
            checks = [dict(id=q, result="未確認", note="新しい種類の仕様は未確認") for q in ids]
            items = [owner, *ids] if owner else ids
            return dict(checks=checks, views=views(*items)) if items else {}

        issue = cli.finding(
            key="kind", title="未知の温度で件数が負になる", when="kind に未知の値が入ったとき",
            place="src/choices.ts", before_answer="不明", before_why="新規関数のため比較できない。",
            before_refs=[], refs=["repo/src/choices.ts:13"], touch=["repo/src/choices.ts:13"],
            brief="温度別の件数が負数になる。", happens="未知の値を渡すと run は -1 を返す。",
            fix="未知の種類にも choose の既定値を使う。")
        point = dict(result="論点", note="未知の温度で choose は 0 を返すが run は -1 を返す。", topics=["kind"])
        worker = dict(answers("E1"), findings=[issue], reviews={"E1": point})
        worker["views"]["E1"]["A"].update(point)
        question = worker["checks"][-1]
        self.assertEqual(question["id"], wanted[-1])
        question.update(result="反例あり", findings=["kind"], note=point["note"])
        worker["views"][question["id"]]["A"].update(point)
        worker["views"]["E1"]["C"].update(result="対象外", note="温度の分岐は権限や機密情報を扱わない。")
        worker["views"]["E1"]["D"].update(result="懸念なし", note="温度の判定は二つの定数との比較で済む。")
        submit = ("submit", key, "--part", "E1")
        cli.send(*submit, stdin=dict(worker, views={"E1": worker["views"]["E1"]}), result=2)
        cli.send(*submit, stdin=dict(worker, views=worker["views"] | views("E2")), result=2)
        for owner in ("E1", question["id"]):
            incomplete = deepcopy(worker)
            del incomplete["views"][owner]["J"]
            self.assertIn("未提出 J", cli.send(*submit, stdin=incomplete, result=2))
        self.assertFalse(lines(run / "work.jsonl"))
        self.assertFalse(lines(run / "review/chat/out.jsonl"))
        cli.send(*submit, stdin=worker)
        saved = (run / "work.jsonl").read_bytes()
        row, = lines(run / "work.jsonl")
        for item in ("E1", question["id"]):
            self.assertEqual(row["views"][item]["A"]["topics"], ["E1-kind"])
        cli.send(*submit, stdin=worker)
        revised = deepcopy(worker["views"])
        revised["E1"]["B"]["note"] = "空の種類で返す件数をまだ確認していない。"
        cli.send(*submit, stdin=dict(worker, views=revised), result=2)
        self.assertEqual((run / "work.jsonl").read_bytes(), saved)
        cli.send("finish", key, result=2)
        cli.send("submit", key, "--finish", stdin=dict(answers(None), about=cli.about()))
        cli.send("probe", key, "chat-1", stdin=dict(blocked="未知の温度の仕様がない。", setup="既定の件数を確認する。"))
        report = json.loads(cli.send("list", key, "--json"))
        targets = {r["id"]: r["targets"] for r in report["views"] if r["targets"]}
        self.assertEqual(targets, {"E1/A": ["chat-1"], question["id"] + "/A": ["chat-1"]})
        listing = cli.send("list", key)
        self.assertIn("同じ入力", listing)
        self.assertIn("掲載漏れ 0件", listing)
        details = cli.send("context", key, "views")
        self.assertIn("10観点の記録", details)
        self.assertIn("J アクセシビリティ", listing)
        for axis in ("A", "C", "D", "J"):
            self.assertIn(worker["views"]["E1"][axis]["note"], details)
        (run / "input" / graph.DB).unlink()
        self.assertIn("解析グラフ", cli.send("list", key, result=2))
        self.assertIn("解析グラフ", cli.send(*args, "--graph", "--focus", result=2))


if __name__ == "__main__":
    unittest.main()
