"""Evidence and consistency checks shared by ordered and split graph reviews."""
import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import bundle, graph, nine, intake, results
from prreview.core import Problem
from nine_fixture import views


class GraphViews(unittest.TestCase):
    def setUp(self):
        self.card = dict(id="E1", file="a.ts", refs=["before/a.ts:5", "repo/a.ts:6"],
                         ranges=[dict(side="before",start=5,end=5),dict(side="repo",start=6,end=8)],
                         questions=[1])
        ex = dict(cards=[self.card], coverage={})
        questions=[dict(fact="（a.ts:7）入力値を丸める")]
        self.plan = dict(graph=dict(schema=graph.SCHEMA),extraction=ex,questions=questions,viewWording=1)
        nine.prepare(self.plan)
        nine.validate_plan(self.plan)
        self.empty=intake.EMPTY_REASON
        self.sub=dict(reviews=dict(E1=dict(result="未確認",note="旧データの範囲が未確認")),
                      views=views("E1"))

    def accept(self, payload, prior=(), check=None):
        return nine.submission(self.plan,prior,payload,self.empty,check)

    def test_current_plan_requires_j_for_each_card_and_question(self):
        self.assertEqual(self.plan["extraction"]["coverage"]["viewCount"], 20)
        self.assertEqual(nine.labels(self.plan)["J"], "アクセシビリティ")
        for item in ("E1", "問い1"):
            self.assertIn("A〜J", nine.prompt(self.plan, item))
            self.assertIn("J アクセシビリティ", nine.prompt(self.plan, item))
            payload = dict(self.sub, checks=[dict(id="問い1", result="未確認")], views=views("E1", "問い1"))
            del payload["views"][item]["J"]
            with self.assertRaisesRegex(Problem, item + " .*未提出 J"):
                self.accept(payload)
        self.plan["extraction"]["coverage"]["viewCount"] = 18
        with self.assertRaises(Problem):
            nine.validate_plan(self.plan)

    def test_new_axis_wording_and_archived_prompt_are_independent(self):
        current = "改修後に不具合が発生している可能性"
        self.assertIn("A " + current, nine.prompt(self.plan,"E1"))
        self.assertIn("改修前にも起きたかは別に判定", nine.guide(self.plan))
        row = dict(self.accept(self.sub), reviews=self.sub["reviews"])
        self.assertEqual(nine.report(self.plan,[row],{},self.empty)["views"][0]["label"], current)
        del self.plan["viewWording"]
        for schema in (7,8):
            self.plan["graph"]["schema"] = schema
            self.assertIn("A 現在の不具合", nine.prompt(self.plan,"E1"))
            self.assertIn("A 現在の不具合", bundle.format_text(self.plan))
            self.assertNotIn(current, bundle.format_text(self.plan))
            saved = nine.report(self.plan,[row],{},self.empty)["views"][0]
            self.assertIn(current, results.view_text(saved))
            self.assertEqual(saved["label"], "現在の不具合")

    def test_schema_6_keeps_the_original_prompts_decisions_and_counts(self):
        self.plan["graph"]["schema"] = 6
        nine.prepare(self.plan)
        nine.validate_plan(self.plan)
        self.assertEqual(self.plan["extraction"]["coverage"]["viewCount"], 18)
        self.assertIn("A〜I", nine.prompt(self.plan, "E1"))
        self.assertNotIn("アクセシビリティ", bundle.format_text(self.plan))
        with self.assertRaises(Problem):
            self.accept(self.sub)
        del self.sub["views"]["E1"]["J"]
        row = dict(self.accept(self.sub), reviews=self.sub["reviews"])
        check = dict(checks=[dict(id="問い1", result="未確認")], views=views("問い1"))
        del check["views"]["問い1"]["J"]
        report = nine.report(self.plan, [row, self.accept(check, [row])], {}, self.empty)
        self.assertEqual(report["viewProgress"]["axisCount"], 9)
        self.assertEqual(report["viewProgress"]["recorded"], 18)
        self.assertEqual([r["id"] for r in report["views"]],
                         [f"{key}/{axis}" for key in ("E1", "問い1") for axis in "ABCDEFGHI"])

    def test_submission_examples_match_each_schema(self):
        for schema in (6, 7, 8):
            self.plan["graph"]["schema"] = schema
            nine.prepare(self.plan)
            guide = nine.guide(self.plan)
            example = json.loads(guide.split("```json")[1].split("```")[0])
            example["reviews"] = {"E1": dict(result="論点", topics=["F1"])}
            self.accept(example)

    def test_no_blanket_dismissal_and_preserve_unknown(self):
        self.assertEqual(self.plan["extraction"]["viewRefs"]["問い1"],["repo/a.ts:7"])
        c=self.sub["views"]["E1"]
        c["A"].update(result="論点",topics=["相談1"])
        self.sub["reviews"]["E1"].update(result="論点",topics=["相談1"])
        record=dict(self.accept(self.sub),reviews=self.sub["reviews"])
        q=dict(id="問い1",result="未確認",findings=["f"])
        check=dict(checks=[q],views=views("問い1"))
        check["views"]["問い1"]["J"].update(result="論点",topics=["f"])
        both=[record,self.accept(check,[record])]
        out=nine.report(self.plan,both,dict(f="chat-2"),self.empty)
        self.assertEqual(out["viewProgress"]["outcomes"],{"論点":2,"未確認":18})
        self.assertEqual(out["views"][0]["targets"],["相談1"])
        self.assertEqual(out["views"][-1]["targets"],["chat-2"])
        self.assertEqual(out["views"][-1]["refs"],["repo/a.ts:7"])
        self.assertFalse(nine.progress(self.plan,both,self.empty,{"問い1":q})["missing"])
        with self.assertRaises(Problem):
            nine.progress(self.plan,both,self.empty,{"問い1":dict(q,findings=[])})
        for bad in (dict(q,result="反例なし"),dict(q,findings=["other"])):
            with self.assertRaises(Problem):
                self.accept(dict(check, checks=[bad]),[record])
        with self.assertRaises(Problem):
            self.accept(dict(self.sub,reviews={"E1":dict(result="対象外")}))
        with self.assertRaises(Problem):
            nine.report(self.plan,[*both,record],{},self.empty)

    def test_evidence_must_be_in_scope(self):
        cell=self.sub["views"]["E1"]["H"]
        checked=[]
        cell["refs"]=["repo/a.ts:8","repo/c.ts:1"]
        self.accept(self.sub,check=checked.append)
        self.assertEqual(checked,cell["refs"])
        for refs in ([],[True],[0],["1"],["repo/a.ts:9"],["before/a.ts:6"],
                     ["repo/a.ts:1-99"],[1,"before/a.ts:5"]):
            cell["refs"]=refs
            with self.subTest(refs=refs),self.assertRaises(Problem):
                self.accept(self.sub)

    def test_label_prefixed_placeholders_and_duplicate_reasons(self):
        cells=self.sub["views"]["E1"]
        for note in ("A：問題なし","現在の不具合 なし","改修後に不具合が発生している可能性 なし","Ａ： 対象外","---"):
            cells["A"]["note"]=note
            with self.subTest(note=note), self.assertRaises(Problem):
                self.accept(self.sub)
        cells["A"]["note"]="API の送信制限を確認していない。"
        cells["G"]["note"]="APIの送信制限を確認していない"
        with self.assertRaises(Problem):
            self.accept(self.sub)

    def test_no_evidence_does_not_imply_safe(self):
        self.plan["extraction"]["viewRefs"]["E1"]=[]
        self.accept(self.sub)
        changed=copy.deepcopy(self.sub)
        changed["views"]["E1"]["I"]["result"]="懸念なし"
        with self.assertRaises(Problem):
            self.accept(changed)


if __name__ == "__main__":
    unittest.main()
