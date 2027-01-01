"""Exercise the complete file -> asynchronous mock -> callback workflow offline."""

from copy import deepcopy
import json
import shutil
import unittest

import test_cli as cli
from prreview import screen
from prreview.core import Problem, load

FILE = "src/form.tsx"
FORM = """import React, {useRef} from 'react'
import {useQueue} from "jobs"
export default function Form({label, actions}) {
  const latest = useRef(label)
  latest.current = label
  const queue = useQueue()
  function pick(e) {
    const first = e.currentTarget.files.item(0)
    queue.prepare(e.target.files).then(result => {
      const data = {label:label, result, file:first.name}
      actions.save(data, first.size)
      data.label = "changed after the call"
    }).catch(error => actions.error(error.message))
  }
  return <input type="file" onChange={pick}/>
}"""
SELECT = dict(op="files", selector="input", files=[dict(name="one.csv", size=4, type="text/csv")])
FINISH = dict(op="resolveMock", index=0, value={"rows": 2})
UI = dict(entry=FILE, mocks={"jobs":{"useQueue":{"kind":"factory","members":{"prepare":{"kind":"deferred"}}}}})


def props(label):
    return dict(label=label, actions=dict(save={"$callback":"saved"}, error={"$callback":"failed"}))


def scene(label):
    return dict(props=props(label), steps=[SELECT,dict(op="render",props=props("new")),FINISH])


class AsyncScreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cli.setUpModule()
        cls.addClassCleanup(cli.tearDownModule)
        path = cli.REPO / FILE
        path.write_text(FORM.replace("label:label", "label:latest.current"))
        packages = {"": {}, "node_modules/react":{"version":"18.3.1"},
                    "node_modules/react-dom":{"version":"18.3.1"}}
        (cli.REPO/"package-lock.json").write_text(json.dumps(dict(lockfileVersion=3,packages=packages)))
        cli.git("add", "--", FILE, "package-lock.json")
        cli.git("commit", "-qm", "read current label")
        path.write_text(FORM)
        cli.git("add", "--", FILE)
        cli.git("commit", "-qm", "capture initial label")
        cls.frozen = cli.RUNS / cli.send("start","--repo",cli.REPO,"--base","HEAD~","--new",
            "--title","項目の変更","--description","最後の編集を反映する。").split()[0]

    def setUp(self):
        self.key = self._testMethodName
        self.run = cli.RUNS / self.key
        shutil.copytree(self.frozen,self.run)

    def preview(self,scenario,full=True):
        flags = ["--full"] if full else []
        return json.loads(cli.send("ui-preview", self.key, *flags, stdin=dict(ui=UI,scenario=scenario)))

    def test_stale_callback_is_observed_and_can_return_to_dialogue(self):
        plan = load(self.run/"input/plan.json")
        ref = "repo/src/form.tsx:10-11"
        body = cli.finding(place=FILE,title="完了時に以前の項目名に戻る",refs=[ref],
                           before_refs=["before/src/form.tsx:10-11"],touch=[ref])
        cli.send("submit",self.key,"--finish",stdin=dict(
            about=cli.about(),findings=[body],checked=[p["id"] for p in plan["packets"]],
            checks=[dict(id=f"問い{i+1}",result="未確認",note="確認中")
                    for i in range(len(plan["questions"]))]))
        spec = dict(ui=UI,basis="desc.md:1",mock_basis="repo/src/form.tsx:9",
                    condition="応答前に別の名前へ編集する",observe="callbacks.saved.0.0.label",
                    problem=dict(scenario=scene("old"),expected="new",failure="old"),
                    control=dict(scenario=scene("new"),expected="new"))
        wait = deepcopy(spec)
        for key in ("problem","control"):
            wait[key]["scenario"]["steps"].pop()
        msg = cli.send("probe",self.key,"chat-1",stdin=wait)
        self.assertIn("非同期模擬 index 0 jobs / useQueue.prepare",msg)
        self.assertIn("resolveMock",msg)
        self.assertEqual(json.loads(cli.send("improvements",self.key,"--json"))["count"],1)
        msg = cli.send("probe",self.key,"chat-1",stdin=spec)
        self.assertIn("条件付き再現", msg)
        row = json.loads(cli.send("evidence",self.key,"chat-1"))[-1]
        self.assertEqual(row["proof"]["comparison"],"今回から")
        for side,want in (("before","new"),("repo","old")):
            proof = row["proof"][side]
            self.assertEqual(proof["observations"],proof["replay"])
            frames = proof["observations"]["problem"]["frames"]
            self.assertEqual([screen.observe(f,"callbacks.saved.length") for f in frames],[0,0,0,1])
            self.assertEqual([f["deferred"][0]["status"] for f in frames[1:]],["pending","pending","resolved"])
            self.assertFalse(frames[-1]["requests"])
            self.assertEqual(frames[-1]["callbacks"]["saved"],
                             [[{"label":want,"result":{"rows":2},"file":"one.csv"},4]])
            self.assertEqual(screen.observe(frames[-1],"callbacks.saved.0.0.result.rows"),2)
        self.assertEqual(json.loads(cli.send("improvements",self.key,"--json"))["count"],0)
        self.assertIn("【V1・chat-1】",cli.send("next",self.key))

    def test_rejected_job_and_stale_index(self):
        sc = scene("first")
        sc["steps"][-1] = dict(op="rejectMock",index=0,value="cancelled")
        out = self.preview(sc)["frames"][-1]
        self.assertEqual(out["callbacks"],{"saved":[],"failed":[["cancelled"]]})
        self.assertEqual(out["deferred"][0]["status"],"rejected")
        compact = self.preview(sc,full=False)
        self.assertEqual(compact["callbacks"],{"saved":0,"failed":1})
        self.assertEqual(compact["deferred"],["rejected"])
        self.assertNotIn("cancelled",str(compact))
        sc["steps"].append(FINISH)
        self.assertIn("missing deferred mock",self.preview(sc)["reason"])

    def test_rejects_malformed_plans_before_execution(self):
        for marker in ("", "x.y", "../callback", "constructor", "prototype", [], "a"*65):
            with self.subTest(marker=marker), self.assertRaises(Problem):
                screen.validate(UI,[dict(props={"fn":{"$callback":marker}},steps=[])])
        for marker in ({"$callback":"save","code":"invalid"}, {"$callback":"save","value":2}):
            with self.assertRaises(Problem):
                screen.validate(UI,[dict(steps=[dict(op="render",props={"fn":marker})])])
        with self.assertRaises(Problem):
            screen.validate(UI,[dict(props={str(i):{"$callback":"x"+str(i)} for i in range(33)},steps=[])])
        for file in ({"name":"../a"}, {"name":"a/b"}, {"name":"a\\b"}, {"name":"a","size":-1},
                     {"name":"a","path":"other"}, {"name":"a","content":"payload"}, {"name":"a","type":"a\n"}):
            with self.subTest(file=file),self.assertRaises(Problem):
                screen.validate(UI,[dict(steps=[dict(SELECT,files=[file])])])
        for step in (dict(SELECT,files=[]), dict(FINISH,index=True), dict(FINISH,index=256),
                     dict(op="rejectMock",index=1,value={"bad":1}),dict(op="resolveMock",index=0)):
            with self.subTest(step=step),self.assertRaises(Problem):
                screen.validate(UI,[dict(steps=[step])])
        with self.assertRaises(Problem):
            screen.validate({"entry":FILE,"mocks":{"jobs":{"launch":{"kind":"deferred","value":"no"}}}},[scene("a")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
