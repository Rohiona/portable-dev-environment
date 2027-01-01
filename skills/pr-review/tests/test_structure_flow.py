"""Exercise the human-facing workflow in disposable checkouts."""
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

import test_cli as t
from test_cli import send
from prreview import dry, structure, evidence
from prreview.core import load, Problem


def rule(id, label, sources, **extra):
    return dict({"id": id,"label": label,"from": sources,"doc":"docs/rules.md","anchor":"モデルは画面に依存しない"},**extra)


def add(data):
    for key,body in data.items():
        p=t.REPO/key
        p.parent.mkdir(exist_ok=True,parents=True)
        p.write_text(body)
    t.git("add","--",*data)


class Boundaries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        cls.config=t.REPO.parent/'boundaries.json'
        rules=[
          rule("layers","逆参照",["app/models"],to=["public/ui"],allowTypes=["public/ui/types"]),
          rule("backend","サーバー用",["public"],packages=["internal-admin"],runtimeOnly=True,
               exceptNames=["data.ts"],**{"except":["public/server"]}),
          rule("reverse","公開側での参照",["public"],to=["app"]),
          rule("db","データ更新",["public/ui"],packages=["storage"],members=["write"],runtimeOnly=True),
        ]
        cls.config.write_text(json.dumps({"repo":rules},ensure_ascii=False))
        policy=patch.dict(os.environ,PR_REVIEW_BOUNDARIES=str(cls.config))
        policy.start();cls.addClassCleanup(policy.stop)
        add({
            "docs/rules.md":"規則\nモデルは画面に依存しない。\n",
            "app/tsconfig.json":'{"compilerOptions":{"paths":{"@site/*":["../public/*"]}}}',
            "app/models/a.ts":'import { paint } from "@site/ui/color"\npaint()\n',
            "public/ui/color.ts":"export function paint() {}",
            "public/ui/types/model.ts":"export type Token = string; export const code = 1",
            "public/ui/types/menu.ts":"export type Item = number",
            "public/ui/index.ts":"export const value = 1",
            "public/tsconfig.json":'{"compilerOptions":{"paths":{"@site/*":["./ui/*"]}}}',
            "public/view.ts":"export const p = 0",
        })
        t.git("commit","-qm","before")
        add({
            "app/models/a.ts":'// shifted\nimport { paint } from "@site/ui/color"\npaint()\n',
            "app/models/b.ts":'import type { Token } from "@site/ui/types/model"\n'
              'import { Item } from "@site/ui/types/menu"\n'
              'import { code } from "@site/ui/types/model"\nexport const a:Item=code\n',
            "public/ui/card.ts":'import {watch} from "storage"\nimport type { Value } from "internal-admin/lib"\n'
              'import {doWork} from "internal-admin/api"\n'
              'import { write } from "storage"\nwatch();write();doWork()\n',
            "public/ui/data.ts":'import "internal-admin"',
            "public/server/b.ts":'import "internal-admin"',
            "public/view.ts":'export { a } from "../app/models/b"\n',
            "public/special.test.ts":'import "internal-admin"',
            "public/other.ts":'const task = import("../app/models/a")',
            "public/x.ts":'import { paint } from "@site/color"\npaint()',
            "public/ui/neighbor.ts":"import {value} from '.'\nexport const current = value",
        })
        t.git("commit","-qm","after")
        cls.key=t.start_again()
        cls.root=t.RUNS/cls.key
        cls.meta=load(cls.root/"input/architecture.json")
        cls.plan=load(cls.root/"input/plan.json")

    def test_ts_aliases_and_exceptions(self):
        report=self.meta["boundaries"]
        self.assertEqual(report["status"],"checked")
        items={(x["file"],x["line"],x["rule"]) for x in report["issues"]}
        self.assertEqual(items,{
             ("app/models/b.ts",3,"layers"),("public/ui/card.ts",3,"backend"),("public/ui/card.ts",4,"db"),
             ("public/view.ts",1,"reverse"),("public/other.ts",1,"reverse")})
        self.assertEqual(report["coverage"]["repo"]["exemptTypes"],3)
        self.assertEqual(report["coverage"]["repo"]["unresolvedChanged"],0)
        self.assertEqual(report["coverage"]["before"]["findings"],1)
        self.assertTrue(all(r["basis"]=="repo/docs/rules.md:2" for r in report['issues']))
        self.assertIn("対象版の規約",send("context",self.key,"questions"))
        self.assertIn("docs/rules.md:2",send("context",self.key,"architecture"))

    def test_question_to_proof(self):
        key="architecture-case"
        shutil.copytree(self.root,t.RUNS/key)
        i=next(i for i,x in enumerate(self.meta['groups'],1) if x['family']=='backend')
        line="repo/public/ui/card.ts:3"
        f=t.finding(place="public/ui/card.ts",touch=[line],refs=[line])
        submit(key,self.plan,f,f"A{i}")
        send("next",key,result=2)
        send("probe",key,"chat-1",stdin=dict(architecture="A999"),result=2)
        send("probe",key,"chat-1",stdin=dict(architecture=f"A{i}",members=[2]),result=2)
        send("probe",key,"chat-1",stdin=dict(fact="確認済み",basis=line),result=2)
        send("probe",key,"chat-1",stdin=dict(architecture=f"A{i}"))
        card = send("next",key)
        self.assertIn("構造照合", card)
        self.assertIn("変更前の検査範囲内で backend 0件", card)
        send("answer",key,"V1","ask","規約を確認")
        self.assertIn("規約",send("selected",key))
        send("draft",key,"chat-1",stdin="影響範囲を教えていただけますか？")
        self.assertIn("構造照合",send("drafts",key))

    def test_rule_unavailable_does_not_claim_a_team_policy(self):
        bad=t.REPO.parent/"invalid.json"
        bad.write_text('{"repo":[{}]}')
        with patch.dict(os.environ,PR_REVIEW_BOUNDARIES=str(bad)):
            res=structure._safe_scan(lambda:structure._boundary_scan(self.root/"input",dict(project="repo")))
        self.assertEqual(res["status"],"error")
        self.assertFalse(res["issues"])

    def test_same_rule_repeated_needs_individual_evidence(self):
        data={"checker":{"issues":[dict(file="a.ts",line=n,rule="db-operation",message="query")
                                   for n in [1,2]]},
              "groups":[dict(source="checker",file="a.ts",family="DB",members=[0,1])]}
        q=list(structure.questions(data))
        self.assertEqual(len(q),1)
        self.assertEqual(len(q[0]["sites"]),2)
        self.assertIn("未記録", q[0]["fact"])
        counts = {"db-operation": 8, "db-package": 2, "other": 30}
        data["checker"]["coverage"] = {"before":{"by_rule":counts}}
        fact = next(structure.questions(data))["fact"]
        self.assertEqual(fact.count("db-operation 8件"), 1)
        self.assertNotIn("other", fact)
        self.assertNotIn("db-package", fact)
        self.assertNotIn("40件", fact)


def submit(key,plan,f,target):
    checks=[]
    for i,q in enumerate(plan['questions'],1):
        c=dict(id=f"問い{i}",result="未確認",note="調査中")
        if q.get("reviewKey")==target:
            c.update(result="反例あり",findings=[f['key']])
            c.pop("note")
        checks.append(c)
    send("submit",key,"--finish",stdin=dict(about=t.about(),checked=[p["id"] for p in plan['packets']],checks=checks,findings=[f]))


class Compare(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        add({"src/math.ts":"export function positive(x:number){if(x<0)return 0; return Math.min(50,x*2)}\n",
             "src/theme.ts":'export const palette = (names:string, data:any)=>names.split("/").map(k=>typeof data[k]==="string"?data[k]:"none")\n'})
        t.git("commit","-qm","library")
        add({"src/view.ts":"const limit = (v:number)=>{if(v<0)return 0; return Math.min(50,v*2)}\n",
             "src/picker.ts":'const select = (labels:string, colors:any)=>labels.split("/").map(c=>c in colors?colors[c]:"none")\n',
             "src/fields.ts":"""function read(obj:any,name:string){return obj[name]}
function dimensions(data:any) {
  const out = {scale:1}
  const first = read(data, 'width')
  const width = typeof first === 'number' ? first : Number(first)
  if (Number.isFinite(width)) out.width = width
  const second = read(data, 'height')
  const height = typeof second === 'number' ? second : Number(second)
  if (Number.isFinite(height)) out.height = height
  return out
}"""})
        t.git("commit","-qm","updates")
        cls.frozen=t.RUNS/t.start_again()
        cls.plan=load(cls.frozen/"input/plan.json")
        entries=load(cls.frozen/"input/dry.json")['issues']
        cls.pairs={x['kind']:(f"D{i}",x) for i,x in enumerate(entries,1)}
        assert set(cls.pairs)=={"similar","exact","block"},entries

    def setUp(self):
        self.key=self._testMethodName
        self.root=(t.RUNS/self.key).resolve()
        shutil.copytree(self.frozen,self.root)

    def spec(self,kind,*,one=False):
        index,x=self.pairs[kind]
        refs=[dry.location(x[s]) for s in ['left','right']]
        f=t.finding(place=x["left"]["file"],refs=refs[:1] if one else refs,touch=[refs[0]])
        submit(self.key,self.plan,f,index)
        inputs=[[0],[-3],[6]] if kind!="similar" else [["dark",{"dark":"blue"}],["dark",{"dark":False}]]
        return dict(dry=index,cases=[dict(args=args) for args in inputs],basis=refs[0])

    def test_exact(self):
        self.assertIn("同形",send("context",self.key,"dry"))
        s=self.spec("exact")
        send('probe',self.key,'chat-1',stdin=dict(s,peer=300),result=2)
        self.assertIn("重複照合",send("probe",self.key,"chat-1",stdin=s))
        self.assertIn("3例",send("next",self.key))
        self.assertIn("重複照合",send("probe",self.key,"chat-1","--replay"))
        send("answer",self.key,"V1","fix","依頼",result=2)

    def test_difference_does_not_approve_replacement(self):
        spec=self.spec("similar")
        inp={"cases":spec["cases"]}
        preview=json.loads(send("compare-dry",self.key,spec["dry"],stdin=inp))
        self.assertEqual(preview["differences"][0]["case"],2)
        self.assertNotIn("V1",send("next",self.key,result=2))
        shown=send("probe",self.key,"chat-1",stdin=spec)
        self.assertIn("未確認",shown)
        # Both sides ran and differed. That answers the finding, so the review is not held.
        self.assertIn("指摘と異なる結果",shown)
        self.assertNotIn("V1",send("next",self.key))
        send("amend",self.key,"chat-1","--reason","差は意図的か確認",stdin=dict(fix="なし",touch=[],title="配色の扱いが異なる"))
        self.assertIn("重複照合",send("probe",self.key,"chat-1",stdin=dict(spec,intent="difference")))
        self.assertIn("差を確認",send("next",self.key))

    def test_no_arbitrary_code_or_duplicate_inputs(self):
        k,_=self.pairs["exact"]
        for args in [dict(cases=[{"args":[1]}]*2),dict(cases=[{"args":[1]},{"args":[2]}],source="override"),dict(cases=[])]:
            send("compare-dry",self.key,k,stdin=args,result=2)

    def test_block(self):
        s=self.spec("block")
        self.assertIn("重複照合",send("probe",self.key,"chat-1",stdin=s))
        self.assertIn("代入",send("next",self.key))

    def test_changed_sources_or_missing_reference(self):
        s=self.spec("exact",one=True)
        send("probe",self.key,"chat-1",stdin=s,result=2)
        k,x=self.pairs["exact"]
        (self.root/"input/repo"/x["right"]["file"]).write_text("changed")
        send("compare-dry",self.key,k,stdin=dict(cases=s["cases"]),result=2)
        (self.root/"input/dry.json").write_text("{}")
        send("compare-dry",self.key,k,stdin=dict(cases=s["cases"]),result=2)

    def test_changed_replay_is_unverified(self):
        k,x=self.pairs["exact"]
        args=[{"args":[1]},{"args":[2]}]
        src=dict(value=0,args=[],calls=[],logs=[])
        left=dict(src,loaded=[x["left"]["file"]])
        right=dict(src,loaded=[x["right"]["file"]])
        def emit(a,b):
            return dict(left=[left,left],right=[right,dict(right,value=b)],runtime="quickjs-wasm")
        with patch.object(evidence,"runner",side_effect=[emit(0,0),emit(0,2)]):
            with self.assertRaises(evidence.Unavailable):
                dry.compare(self.root,load(self.root/"input/tree-id.json"),x,1,args,{})


if __name__=="__main__":
    unittest.main()
