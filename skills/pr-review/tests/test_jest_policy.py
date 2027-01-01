"""No live models, remotes, user code or downloaded dependencies."""
from copy import deepcopy
import json
import shutil
from unittest import TestCase, main
from unittest.mock import patch

import test_cli as t
from prreview import core, evidence as ev, jest_policy, jest_runner


TARGET = "src/items.ts"
CONTROL = dict(entry=TARGET, symbol="count", basis="desc.md:1",
               problem=dict(args=[[]], expected=0, failure=1),
               control=dict(args=[[1, 2]], expected=2))
CASE = dict(condition="一覧が空", basis="desc.md:1", jest=dict(
    test="src/count.test.ts", target=TARGET, name="empty", control="normal",
    expected=0, received=1,
    code='import { count } from "./items"\n'
         'test("empty",()=>expect(count([])).toBe(0))\n'
         'test("normal",()=>expect(count([1,2])).toBe(2))'))


class Policy(TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        packages = {"": {}, "node_modules/jest": {"version": "29.7.0"}}
        (t.REPO/"package-lock.json").write_text(json.dumps(dict(lockfileVersion=3, packages=packages)))
        t.git("add", "--", "package-lock.json")
        t.git("commit", "-qm", "synthetic lock")
        key = t.send("start","--repo",t.REPO,"--base","HEAD~2","--new",
                     "--title","一覧","--description","要素の数を返す。").split()[0]
        cls.source=t.RUNS/key
        plan = core.load(cls.source/"input/plan.json")
        t.send("submit",key,"--finish",stdin=dict(
            about=t.about(),checked=[p["id"] for p in plan["packets"]],
            checks=[dict(id=f"問い{i+1}",result="未確認",note="確認待ち。")
                    for i in range(len(plan["questions"]))],
            findings=[t.finding(), t.finding(key="other",title="もう一つの候補")]))

    def setUp(self):
        self.key=self._testMethodName
        self.run=(t.RUNS/self.key).resolve()
        shutil.copytree(self.source,self.run)
        self.item="chat-1"
        self.repo=("--jest-repo",t.REPO)

    def probe(self,spec,*,item="chat-1",error=False,trust=True):
        return t.send("probe",self.key,item,*(self.repo if trust else ()),stdin=spec,result=2 if error else 0)

    def test_no_shortcut(self):
        self.assertIn("Jest 優先",t.send("tests",self.key,self.item))
        self.assertIn("先に",self.probe(CONTROL,error=True))
        self.assertIn("先に",self.probe(CONTROL,error=True,trust=False))
        self.assertIn("先に",self.probe(dict(blocked="任意の理由",setup="準備"),error=True))
        self.assertIn("先に",t.send("ui-preview",self.key,stdin=dict(ui=dict(entry=TARGET)),result=2))
        bad=deepcopy(CASE)
        del bad["jest"]["control"]
        self.probe(bad,error=True)
        self.probe(CONTROL,error=True)
        self.assertFalse((self.run/"verification.jsonl").exists())
        counts=json.loads(t.send("usage",self.key))["traffic"]["plans"]
        self.assertEqual(counts["probe"]["methods"]["jest"]["rejected"],1)
        self.assertEqual(counts["ui-preview"]["methods"]["ui"]["rejected"],1)

    def test_preview_needs_the_matching_attempt_and_target(self):
        target = dict(ui=dict(entry=TARGET))
        with self.assertRaises(core.Problem):
            jest_policy.preview(self.run, target, self.item, str(t.REPO))
        self.probe(CASE)
        self.assertEqual(jest_policy.preview(self.run, target, self.item, str(t.REPO))["source"],
                         "environment")
        for k, spec in ((None,target),("chat-2",target),(self.item,dict(ui=dict(entry="src/other.ts")))):
            with self.subTest(key=k), self.assertRaises(core.Problem):
                jest_policy.preview(self.run, spec, k, str(t.REPO))

    def test_untrusted_probe_never_unlocks(self):
        self.assertIn("未実行",self.probe(CASE,trust=False))
        self.probe(CONTROL,error=True)
        self.probe(CONTROL,error=True,trust=False)
        self.assertIn("未確認",t.send("evidence",self.key))

    def test_dependency_failure_is_bound_and_rechecked(self):
        self.assertIn("固定依存",self.probe(CASE))
        self.probe(CONTROL,item="chat-2",error=True)
        self.probe(CONTROL,trust=False,error=True)
        with self.assertRaises(core.Problem):
            jest_policy.allow(self.run,core.load(self.run/"source.json"),TARGET,
                              core.lines(self.run/"verification.jsonl")[0],str(t.REPO/"src"))
        self.assertIn("QuickJS の使用理由",self.probe(CONTROL))
        self.assertIn("再現済み",t.send("probe",self.key,self.item,"--replay",*self.repo))
        first,second,third=core.lines(self.run/"verification.jsonl")
        for row in (second,third):
            self.assertEqual(row["proof"]["fallback"]["attempt"],first["id"])
            self.assertNotIn(str(t.REPO),str(row))
        with patch.object(jest_runner,"environment",return_value=object()):
            with self.assertRaises(core.Problem):
                jest_policy.allow(self.run,core.load(self.run/"source.json"),TARGET,third,str(t.REPO))
        t.send("amend",self.key,self.item,"--reason","確認する入力を変更",
               stdin=dict(when="配列が空のまま送信した場合"))
        self.probe(CONTROL,error=True)

    def test_bad_extra_module_or_timeout_is_not_an_environment_failure(self):
        b=core.validated_board(self.run)
        plan=deepcopy(CASE)
        plan["jest"]["modules"]=["unlisted"]
        with patch.object(jest_runner,"environment",side_effect=[core.Problem("未登録"),object()]) as env:
            ev.record(self.run,b,self.item,plan,jest_repo=str(t.REPO))
            self.assertEqual(env.call_args_list[-1].args[-1],[])
        self.probe(CONTROL,error=True)
        with patch.object(jest_runner,"environment",return_value=(None,None,{"jest":"29"})), \
             patch.object(jest_runner,"execute",side_effect=ev.Unavailable("時間切れ")):
            ev.record(self.run,b,self.item,plan,jest_repo=str(t.REPO))
        self.probe(CONTROL,error=True)

    def test_lock_scope_and_unknown_metadata(self):
        group=dict(dependencies={"package-lock.json":"abc","packages/b/package-lock.json":"def"},
                   jest={"package-lock.json":True,"packages/b/package-lock.json":False})
        self.assertIsNone(jest_policy.unsupported(group,TARGET))
        self.assertIsNotNone(jest_policy.unsupported(group,"packages/b/src/a.ts"))
        self.assertIsNone(jest_policy.unsupported(group,"packages/bee/src/a.ts"))
        del group["jest"]
        self.assertIsNone(jest_policy.unsupported(group,TARGET))
        (self.run/"input/inventory.json").write_text("{}")
        self.assertIn("収集",self.probe(CONTROL,error=True))


if __name__=="__main__":
    main(verbosity=2)
