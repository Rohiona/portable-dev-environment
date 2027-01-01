"""Evidence and consistency checks shared by ordered and split graph reviews."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import nine, intake
from prreview.core import Problem
from nine_fixture import views


class NineViews(unittest.TestCase):
    def setUp(self):
        self.card = dict(id="E1", file="a.ts", refs=["before/a.ts:5", "repo/a.ts:6"],
                         ranges=[dict(side="before",start=5,end=5),dict(side="repo",start=6,end=8)],
                         questions=[1])
        ex = dict(cards=[self.card], coverage={})
        questions=[dict(fact="（a.ts:7）入力値を丸める")]
        nine.prepare(ex,questions)
        self.plan = dict(graph=dict(schema=6),extraction=ex,questions=questions)
        nine.validate_plan(self.plan)
        self.empty=intake.EMPTY_REASON
        self.sub=dict(reviews=dict(E1=dict(result="未確認",note="旧データの範囲が未確認")),
                      views=views("E1"))

    def accept(self, payload, prior=(), check=None):
        return nine.submission(self.plan,prior,payload,self.empty,check)

    def test_no_blanket_dismissal_and_preserve_unknown(self):
        self.assertEqual(self.plan["extraction"]["viewRefs"]["問い1"],["repo/a.ts:7"])
        c=self.sub["views"]["E1"]
        c["A"].update(result="論点",topics=["相談1"])
        self.sub["reviews"]["E1"].update(result="論点",topics=["相談1"])
        record=dict(self.accept(self.sub),reviews=self.sub["reviews"])
        q=dict(id="問い1",result="未確認",findings=["f"])
        check=dict(checks=[q],views=views("問い1"))
        check["views"]["問い1"]["H"].update(result="論点",topics=["f"])
        both=[record,self.accept(check,[record])]
        out=nine.report(self.plan,both,dict(f="chat-2"),self.empty)
        self.assertEqual(out["viewProgress"]["outcomes"],{"論点":2,"未確認":16})
        self.assertEqual(out["views"][0]["targets"],["相談1"])
        self.assertEqual(out["views"][-2]["targets"],["chat-2"])
        self.assertEqual(out["views"][-2]["refs"],["repo/a.ts:7"])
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
        for note in ("A：問題なし","現在の不具合 なし","Ａ： 対象外","---"):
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
