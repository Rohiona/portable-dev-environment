"""Small real React components in a disposable Git history; no provider or browser service."""

import json
import shutil
import unittest
from copy import deepcopy
from unittest.mock import patch

import test_cli as t
from prreview import screen, evidence
from prreview.core import load, Problem

FILE = "src/card.tsx"
LINE = "repo/src/card.tsx:6"
CODE = """import React, {useState} from "react"
import {format} from "./label"
export default function Card({silent=false}) {
  const [title, setTitle] = useState("start")
  const load = () => fetch("/cards").then(r=>r.json())
     .then(x=>setTitle(format(x.title))).catch(()=>setTitle(silent?"":"error"))
  return <div><button id="load" onClick={load}>load</button><p>{title}</p></div>
}"""


def plan():
    sc = dict(props=dict(silent=True),
              steps=[dict(op="click", selector="#load"), dict(op="reject", index=0)])
    normal = deepcopy(sc)
    normal["props"]["silent"] = False
    return dict(ui={"entry": FILE}, basis="desc.md:1", observe="text",
                condition="模擬したデータ取得で通信が失敗",
                problem={"scenario": sc, "expected": "loaderror", "failure": "load"},
                control={"scenario": normal, "expected": "loaderror"})


class Screen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        path = t.REPO / FILE
        path.write_text(CODE.replace('silent?"":"error"', '"error"'))
        (t.REPO/"src/label.ts").write_text("export const format = s => 'card-' + s")
        packages = {"": {}, "node_modules/react": {"version": "18.3.1"},
                    "node_modules/react-dom": {"version": "18.3.1"}}
        (t.REPO/"package-lock.json").write_text(json.dumps(dict(lockfileVersion=3, packages=packages)))
        t.git("add", "--", FILE, "src/label.ts", "package-lock.json")
        t.git("commit", "-qm", "card before")
        path.write_text(CODE)
        t.git("add", "--", FILE)
        t.git("commit", "-qm", "card after")
        cls.frozen = t.RUNS/t.send("start","--repo",t.REPO,"--base","HEAD~","--new",
            "--title","カード","--description","失敗したらエラーを表示する。").split()[0]

    def setUp(self):
        self.key=self._testMethodName
        self.root=(t.RUNS/self.key).resolve()
        shutil.copytree(self.frozen,self.root)

    def submit(self):
        manifest=load(self.root/"input/plan.json")
        body=t.finding(place=FILE,title="失敗しても案内が出ない",refs=[LINE],
                       before_refs=["before/src/card.tsx:6"],touch=[LINE])
        t.send("submit",self.key,"--finish",stdin=dict(
            about=t.about(),findings=[body],checked=[p["id"] for p in manifest["packets"]],
            checks=[dict(id=f"問い{i+1}",result="未確認",note="確認待ち。")
                    for i in range(len(manifest["questions"]))]))

    def test_evidence_and_selected(self):
        self.submit()
        self.assertIn("条件付き再現",t.send("probe",self.key,"chat-1",stdin=plan()))
        record=json.loads(t.send("evidence",self.key,"chat-1"))[-1]
        self.assertEqual(record["proof"]["comparison"],"今回から")
        for side in ["repo","before"]:
            proof=record["proof"][side]
            self.assertEqual(proof["react"]["actual"],proof["react"]["versions"])
            self.assertEqual(proof["react"]["lock"],"package-lock.json")
            self.assertEqual(proof["observations"],proof["replay"])
            self.assertIn("src/label.ts",proof["sources"])
        self.assertEqual(record["proof"]["repo"]["actual"],"load")
        view=t.send("next",self.key)
        self.assertIn("実機・実通信は未確認",view)
        t.send("answer",self.key,"V1","ask","条件を聞く")
        self.assertIn("条件付き再現",t.send("selected",self.key))

    def test_brief_preview_and_approval(self):
        args=dict(ui=plan()["ui"],scenario=plan()["problem"]["scenario"])
        args["scenario"]["steps"][1]=dict(op="resolve",index=0,value={"title":"ok"})
        brief=t.send("ui-preview",self.key,stdin=args)
        details=t.send("ui-preview",self.key,"--full",stdin=args)
        self.assertLess(len(brief),len(details))
        self.assertEqual(json.loads(brief)["text"],"loadcard-ok")
        self.assertEqual(json.loads(details)["frames"][1]["requests"][0]["status"],"pending")
        self.assertFalse((self.root/"verification.jsonl").exists())
        self.assertIn("計測中",t.send("budget",self.key))
        path=self.root/"budget.json"
        state=load(path);state["since"]-=610000
        path.write_text(json.dumps(state))
        self.assertIn("回答待ち",t.send("ui-preview",self.key,stdin=args,result=2))
        self.assertIn("計測中",t.send("budget",self.key,"continue","続行"))
        t.send("budget",self.key,"end")

    def test_invalid_plan(self):
        s=plan()
        sc=s["problem"]["scenario"]
        for step in [dict(op="script",code="return true"),dict(op="navigate",url="/",reader=1),
                     dict(op="resolve",index=-1,value=None),dict(op="tick",ms=-1),
                     dict(op="click",selector="#load",extra=True)]:
            with self.assertRaises(Problem):
                screen.validate(s["ui"],[dict(sc,steps=[step])])
        self.submit()
        hidden = deepcopy(s)
        hidden["problem"]["scenario"]["hidden"] = "p"
        for spec in [dict(s,observe="private"),dict(s,ui={"entry":"../other.ts"}),
                     hidden,dict(s,control=s["problem"]),dict(s,ui={"entry":FILE,"mocks":{"lib":{"x":{"kind":"js"}}}})]:
            t.send("probe",self.key,"chat-1",stdin=spec,result=2)

    def test_unavailable_entry_and_tamper(self):
        s=dict(ui=plan()["ui"],scenario=plan()["problem"]["scenario"])
        missing={**s,"ui":{"entry":"src/not-here.tsx"}}
        self.assertEqual(json.loads(t.send("ui-preview",self.key,stdin=missing))["state"],evidence.UNKNOWN)
        (self.root/"input/repo"/FILE).write_text("export default 123")
        t.send("ui-preview",self.key,stdin=s,result=2)

    def test_unversioned_record_never_reenters_dialogue(self):
        self.submit()
        t.send("probe",self.key,"chat-1",stdin=plan())
        path = self.root/"verification.jsonl"
        row = json.loads(path.read_text())
        del row["proof"]["repo"]["react"]
        path.write_text(json.dumps(row)+"\n")
        original = path.read_bytes()
        self.assertIn("今提示できる指摘はありません",t.send("next",self.key))
        self.assertIn("未照合",t.send("usage",self.key))
        self.assertEqual(path.read_bytes(),original)
        self.assertIn("条件付き再現",t.send("probe",self.key,"chat-1","--replay"))
        self.assertIn("V1", t.send("next",self.key))

    def test_no_diagnostics_or_incomplete_results_pass_silently(self):
        spec=plan()
        def result(title,**kwargs):
            final={"logs":[],"timers":0,"requests":[],"positions":[],"text":title,**kwargs}
            return dict(frames=[final])
        a=result("load")
        b=result("loaderror")
        def observe(problem,control,repeat):
            pair=lambda *rows:dict(runtime="test",react={"version":"test"},sources={},results=list(rows))
            with patch.object(screen,"simulate",side_effect=[pair(problem,control),pair(control,repeat)]):
                return screen.experiment(None,None,spec,"repo")
        for invalid in [result("load",timers=1),result("load",positions=[{"status":"pending"}]),
                        result("load",requests=[{"status":"pending"}]),
                        result("load",logs=[{"level":"error","text":"unexpected"}])]:
            self.assertEqual(observe(invalid,b,invalid)["state"],"不成立")
        self.assertEqual(observe(a,b,b)["state"],"不成立")
        self.assertEqual(observe(a,a,a)["state"],"不成立")
        self.assertEqual(observe(b,b,b)["state"],"期待どおり")
        self.assertEqual(observe(a,b,a)["state"],"問題を観測")


if __name__=="__main__":
    unittest.main()
