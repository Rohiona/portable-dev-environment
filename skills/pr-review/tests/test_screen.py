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

# Imports that no file in the tree provides, as an application screen has.
OUTER = """import React from "react"
import {Badge, tone} from "widgets"
import theme from "theme-kit"
import {format} from "./label"
export default function Outer() {
  return <Badge tone={tone("ok")}>{format(theme)}</Badge>
}"""


# Logs the failure and shows it only after one timer has registered the next, as an animated notice does.
NOTICE = """import React, {useState} from "react"
export default function Notice({quiet=false}) {
  const [text, setText] = useState("idle")
  const load = () => fetch("/notes").then(r=>r.json()).then(x=>setText(x.title))
    .catch(e=>{console.error("load failed", String(e))
      setTimeout(()=>setTimeout(()=>setText(quiet?"":"failed"),200),100)})
  return <div><button id="load" onClick={load}>load</button><p>{text}</p></div>
}"""


def observed(spec, problem, control, repeat):
    """Judge final screens the engine is said to have returned, without running it."""
    pair = lambda *rows: dict(runtime="test", react={"version": "test"}, sources={}, results=list(rows))
    # Any further run, made to measure a waiting timer, finds no engine here.
    runs = [pair(problem, control), pair(control, repeat), *[evidence.Unavailable("no engine")] * 8]
    with patch.object(screen, "simulate", side_effect=runs):
        return screen.experiment(None, None, spec, "repo")


def final(title, **kwargs):
    return dict(frames=[{"logs": [], "timers": 0, "requests": [], "positions": [], "text": title, **kwargs}])


def plan():
    sc = dict(props=dict(silent=True),
              steps=[dict(op="click", selector="#load"), dict(op="reject", index=0)])
    normal = deepcopy(sc)
    normal["props"]["silent"] = False
    return dict(ui={"entry": FILE}, basis="desc.md:1", observe="text",
                condition="模擬したデータ取得で通信が失敗",
                problem={"scenario": sc, "expected": "loaderror", "failure": "load"},
                control={"scenario": normal, "expected": "loaderror"})


class CallObservation(unittest.TestCase):
    def test_nested_declarations_are_bounded_and_literal_values_stay_data(self):
        def validate(definition):
            screen.validate({"entry":FILE,"mocks":{"lib":{"read":definition}}}, [{"steps":[]}])

        leaf = {"kind":"identity"}
        def obj(child):
            return {"kind":"object", "members":{"data":child}}
        deep = obj(obj(obj(obj(leaf))))
        validate(deep)
        validate({"kind":"value", "value":{"kind":"object", "members":{"bad":{"kind":"js"}}}})
        for bad in (
            obj(deep), obj({"kind":"js"}), obj(None), obj({"kind":"prop", "key":"__proto__"}),
            {"kind":"object","members":{"x.y":leaf}}, {"kind":"factory","members":[]},
            {"kind":"object","members":{"prototype":leaf}}, {"kind":"factory","members":{}},
            {"kind":"factory","members":{"x":leaf},"value":0}, {"kind":"identity","code":"invalid"},
            {"kind":"return","members":{"x":leaf}}, {"kind":"object","members":{"k"+str(i):leaf for i in range(65)}},
            {"kind":"factory","members":{"k"+str(i):obj(obj(obj(leaf))) for i in range(64)}},
        ):
            with self.subTest(kind=bad["kind"]), self.assertRaises(Problem):
                validate(bad)

    def test_count_label_preserves_other_observations(self):
        spec = plan()
        spec["problem"]["expected"] = 1
        row = dict(state=evidence.CONDITIONAL, reason="確認", plan=spec, proof=dict(repo=dict(actual=2, control=1)))
        spec["observe"] = dict(module="./transport.v2", name="load")
        self.assertIn("./transport.v2 / load の呼び出し回数　期待 1、観測 2、対照 1", evidence.show(row))
        spec["observe"] = "calls.length"
        self.assertIn("calls.length　期待 1、観測 2、対照 1", evidence.show(row))
        spec["symbol"] = "format"
        self.assertIn("format　期待 1、観測 2、対照 1", evidence.show(row))

    def test_count_only_the_selected_module_and_export(self):
        target = dict(module="./transport.v2", name="load")
        other = [dict(target, name="style"), dict(target, module="cache")]
        a, b = final("", calls=other), final("", calls=[target, *other, target])
        spec = plan()
        spec["observe"] = target
        spec["problem"].update(expected=2, failure=0)
        spec["control"]["expected"] = 2
        result = observed(spec, a, b, a)
        self.assertEqual((result["state"], result["actual"], result["control"]), ("問題を観測", 0, 2))
        frame = b["frames"][0]
        self.assertEqual(screen.observe(frame, "calls.length"), 4)
        self.assertEqual(screen.observe(frame, "calls.1.name"), "style")
        with self.assertRaises(evidence.Unavailable):
            screen.observe({}, target)


class Screen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        path = t.REPO / FILE
        path.write_text(CODE.replace('silent?"":"error"', '"error"'))
        (t.REPO/"src/label.ts").write_text("export const format = s => 'card-' + s")
        (t.REPO/"src/outer.tsx").write_text(OUTER)
        (t.REPO/"src/notice.tsx").write_text(NOTICE)
        (t.REPO/"src/options.tsx").write_text("""import React from "react"
import controls, {useOptions} from "toolkit"
export default function Field({active}) {
  const {labels, fallback} = useOptions()
  return <controls.Label value={active ? labels.translate("active") : fallback}/>
}
""")
        packages = {"": {}, "node_modules/react": {"version": "18.3.1"},
                    "node_modules/react-dom": {"version": "18.3.1"}}
        (t.REPO/"package-lock.json").write_text(json.dumps(dict(lockfileVersion=3, packages=packages)))
        t.git("add", "--", FILE, "src/label.ts", "src/outer.tsx", "src/notice.tsx", "src/options.tsx", "package-lock.json")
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

    def test_mock_call_observation_uses_logged_exports(self):
        info = load(self.root/"source.json")
        tree = evidence.artifact(self.root, info, "tree-id.json")
        spec = plan()
        spec.update(observe={"module": "./label", "name": "format"}, mock_basis="repo/src/card.tsx:2")
        spec["ui"]["mocks"] = {"./label": {"format": {"kind": "return", "value": "formatted"},
                                          "Badge": {"kind": "children"}}}
        spec["problem"].update(expected=1, failure=0)
        spec["control"]["expected"] = 1
        for key, op in (("problem", "reject"), ("control", "resolve")):
            spec[key]["scenario"] = dict(steps=[dict(op="click", selector="#load"),
                                               dict(op=op, index=0, value={"title": "card"})])
        item = {"body": {"refs": [LINE]}}
        proof = {}
        state, _ = screen.verify(self.root, info, tree, item, spec, proof)
        self.assertEqual(state, evidence.CONDITIONAL)
        for side in ("repo", "before"):
            self.assertEqual((proof[side]["actual"], proof[side]["control"]), (0, 1))
        # A typo or a mock whose calls are never logged must not look like zero calls.
        for field in [dict(module="./unknown", name="format"), dict(module="./label", name="Badge"),
                      dict(module="./label"), dict(spec["observe"], extra=True), dict(module=[], name="format")]:
            with self.subTest(field=field), self.assertRaises(Problem):
                screen.verify(self.root, info, tree, item, dict(spec, observe=field), {})

    def test_factory_and_object_preview_and_verify(self):
        mocks = {"toolkit":{
            "default":{"kind":"object","members":{"Label":{"kind":"prop","key":"value"}}},
            "useOptions":{"kind":"factory","members":{
                "labels":{"kind":"object","members":{"translate":{"kind":"identity"}}},
                "fallback":{"kind":"value","value":"idle"}}},
        }}
        ui = {"entry":"src/options.tsx", "mocks":mocks}
        active = {"props":{"active":True},"steps":[]}
        inactive = {"props":{"active":False},"steps":[]}
        for scene,expected in ((active,"active"),(inactive,"idle")):
            frame = json.loads(t.send("ui-preview",self.key,"--full",stdin=dict(ui=ui,scenario=scene)))["frames"][-1]
            self.assertEqual(frame["text"],expected)
        key = {"module":"toolkit","name":"useOptions.labels.translate"}
        spec = dict(ui=ui,condition="ラベルを用意した場合だけ翻訳が呼ばれる",observe=key,
                    basis="desc.md:1",mock_basis="repo/src/options.tsx:2",
                    problem=dict(scenario=inactive,expected=1,failure=0),
                    control=dict(scenario=active,expected=1))
        item = {"body":{"refs":["repo/src/options.tsx:5"]}}
        info = load(self.root/"source.json")
        tree = evidence.artifact(self.root, info, "tree-id.json")
        proof = {}
        state,_ = screen.verify(self.root,info,tree,item,spec,proof)
        self.assertEqual(state,evidence.CONDITIONAL)
        for side in ("repo","before"):
            self.assertEqual((proof[side]["actual"],proof[side]["control"]),(0,1))
            self.assertEqual(proof[side]["observations"],proof[side]["replay"])
        for name in ("default","useOptions.labels","useOptions.missing","useOptions.fallback",
                     "useOptions..translate","useOptions.labels.translate.bad"):
            with self.subTest(name=name), self.assertRaises(Problem):
                screen.verify(self.root,info,tree,item,dict(spec, observe=dict(key,name=name)),{})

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
        view=t.send("next",self.key)
        for text in ("今提示できる指摘はありません","改善課題","未確認","未照合"):
            self.assertIn(text,view)
        self.assertIn("未照合",t.send("next",self.key,"chat-1",result=2))
        self.assertIn("未照合",t.send("usage",self.key))
        self.assertEqual(path.read_bytes(),original)
        self.assertIn("条件付き再現",t.send("probe",self.key,"chat-1","--replay"))
        self.assertIn("V1", t.send("next",self.key))

    def test_stopped_run_names_what_to_correct(self):
        s=dict(ui={"entry":"src/outer.tsx"},scenario=dict(steps=[]))
        reason=json.loads(t.send("ui-preview",self.key,stdin=s))["reason"]
        for text in ('"widgets"（Badge、tone）','"theme-kit"（default）',"src/outer.tsx","模擬に同じ指定子"):
            self.assertIn(text,reason)
        s["ui"]["mocks"]={"widgets":{"Badge":{"kind":"children"}},
                          "theme-kit":{"default":{"kind":"value","value":"plain"}}}
        reason=json.loads(t.send("ui-preview",self.key,stdin=s))["reason"]
        self.assertIn('模擬に足りない名前　"widgets"（tone）',reason)
        self.assertNotIn("theme-kit",reason)
        s["ui"]["mocks"]["widgets"]["tone"]={"kind":"return","value":"green"}
        self.assertEqual(json.loads(t.send("ui-preview",self.key,stdin=s))["text"],"card-plain")
        # A script that cannot be played as written says which step and why.
        card=dict(ui=plan()["ui"],scenario=dict(steps=[dict(op="click",selector="#load"),dict(op="reject",index=3)]))
        reason=json.loads(t.send("ui-preview",self.key,stdin=card))["reason"]
        self.assertIn("UI step failed at 2",reason)
        self.assertIn("missing request　台本の resolve / reject が指す番号の通信",reason)
        card["scenario"]["steps"]=[dict(op="click",selector="#absent")]
        reason=json.loads(t.send("ui-preview",self.key,stdin=card))["reason"]
        self.assertIn("操作の対象　#absent　selector must match exactly once　セレクターに当たる要素が0件か複数です。",reason)
        self.assertFalse((self.root/"verification.jsonl").exists())

    def test_stop_reason_is_one_bounded_line(self):
        # Text from the reviewed tree is data. Keep it on one line and cap it, whatever it holds.
        long=dict(error="UI module failed",detail=dict(
            thrown=dict(message="boom\n\x1b[31m"*200,at=dict(file="src/a.tsx",code="call()\n"*90)),
            missing=[dict(name="pkg\n"+"x"*900,names=["a"]*40,files=["f"]*9,more="many")]*40))
        text=evidence.explain(long)
        self.assertTrue(text.replace("　"," ").isprintable() and len(text)<=1200)
        self.assertEqual(evidence.explain(dict(error="probe failed",detail="text")),"probe failed")
        self.assertEqual(evidence.explain(dict(error="UI step failed at 1",detail=dict(thrown=dict(message="history")))),
                         "UI step failed at 1　実行中のエラー　history　back / forward で動かせる履歴がありません。")

    def test_no_diagnostics_or_incomplete_results_pass_silently(self):
        spec=plan()
        a=final("load")
        b=final("loaderror")
        observe=lambda *screens:observed(spec,*screens)
        for invalid in [final("load",timers=1),final("load",positions=[{"status":"pending"}]),
                        final("load",requests=[{"status":"pending"}]),
                        final("load",logs=[{"level":"error","text":"unexpected"}])]:
            self.assertEqual(observe(invalid,b,invalid)["state"],"不成立")
        self.assertEqual(observe(a,b,b)["state"],"不成立")
        self.assertEqual(observe(a,a,a)["state"],"不成立")
        self.assertEqual(observe(b,b,b)["state"],"期待どおり")
        self.assertEqual(observe(a,b,a)["state"],"問題を観測")

    def test_stop_names_the_log_and_what_is_waiting(self):
        # The reviewed screen logs its failure and leaves a timer behind. The first
        # stop says both, on both sides, so one correction is enough.
        tree=evidence.artifact(self.root,load(self.root/"source.json"),"tree-id.json")
        spec=plan()
        spec["ui"]={"entry":"src/notice.tsx"}
        for k,quiet in (("problem",True),("control",False)):
            spec[k]["scenario"]["props"]={"quiet":quiet}
            spec[k]["expected"]="loadfailed"
        stopped=screen.experiment(self.root,tree,spec,"repo")
        logs=stopped["observations"]["problem"]["frames"][-1]["logs"]
        self.assertEqual([x["level"] for x in logs],["error"])
        self.assertIn("load failed",logs[0]["text"])
        self.assertEqual(stopped["state"],"不成立")
        for k in ("problem","control"):
            self.assertIn(f"{k} 側　実際 error「{logs[0]['text']}」　台本 なし",stopped["reason"])
            # The timer seen at the stop runs in 100 ms and registers another: 300 ms clears both.
            self.assertEqual(stopped["observations"][k]["frames"][-1]["waits"],[{"ms":100,"every":0}])
            self.assertIn(f"{k} 側　タイマー 1件（tick で 300 ミリ秒進めると無くなります）",stopped["reason"])
        for lead in ("想定外の警告またはエラーがありました。","通信・位置情報・タイマーに待機中の処理があります。"):
            self.assertIn(lead,stopped["reason"])
        for k in ("problem","control"):
            spec[k]["logs"]=logs
            spec[k]["scenario"]["steps"].append(dict(op="tick",ms=300))
        fixed=screen.experiment(self.root,tree,spec,"repo")
        self.assertEqual((fixed["state"],fixed["actual"],fixed["control"]),("問題を観測","load","loadfailed"))
        # Through the command, the reviewer reads the same reason for a request left unanswered.
        self.submit()
        card=plan()
        for k in ("problem","control"):card[k]["scenario"]["steps"].pop()
        said=t.send("probe",self.key,"chat-1",stdin=card)
        self.assertIn("判定できず　通信・位置情報・タイマーに待機中の処理があります。　"
                      "problem 側　通信 index 0 GET /cards　control 側　通信 index 0 GET /cards",said)
        self.assertIn("改善課題",said)
        self.assertNotIn("一問一答に進めません",said)

    def test_stop_reason_holds_whatever_the_log_or_script_says(self):
        spec=plan()
        spec["problem"]["logs"]={"level":"error"}
        spec["control"]["pending"]="応答前の表示を調べる"
        noisy=final("load",logs=[{"level":"error","text":"boom\n\x1b[31m"*400},{"level":"info","text":"skipped"},
                                 *[{"level":"warn","text":f"w{i}"} for i in range(5)]],
                    timers=2,waits=[{"ms":0,"every":0},{"ms":40,"every":40}],positions=[{"status":"pending"}],
                    requests=[{"status":"ok","url":"/a","method":"GET"},
                              {"status":"pending","url":"/cards?x=1","method":"POST"}])
        waiting=final("loaderror",requests=[{"status":"pending","url":"/b","method":"GET"}])
        reason=observed(spec,noisy,waiting,noisy)["reason"]
        self.assertTrue(reason.replace("　"," ").isprintable() and len(reason)<1200)
        for text in ('台本 {"level": "error"}',"ほか3件","通信 index 1 POST /cards?x=1","位置情報 1件",
                     "タイマー 2件（次は 0 ミリ秒後。無くなるまでの時間は確かめられませんでした。"
                     "40 ミリ秒ごとの繰り返しは tick では無くなりません）"):
            self.assertIn(text,reason)
        # A side that declared its wait, and logs below a warning, are not reported.
        self.assertNotIn("control 側",reason)
        self.assertNotIn("skipped",reason)
        # A result recorded before the remaining time was kept still names the timer.
        self.assertIn("problem 側　タイマー 1件　",observed(plan(),final("load",timers=1),final("loaderror"),
                                                    final("load",timers=1))["reason"])

    def test_declared_wait_with_only_timers_left_is_measured(self):
        # Every call is answered and only timers are left. Declaring a wait does not pass the
        # screen as it stands: the clock is moved here and the observed value is compared.
        tree=evidence.artifact(self.root,load(self.root/"source.json"),"tree-id.json")
        spec=plan()
        spec["ui"]={"entry":"src/notice.tsx"}
        for k,quiet in (("problem",True),("control",False)):
            spec[k]["scenario"]["props"]={"quiet":quiet}
            spec[k]["pending"]="失敗直後の表示を調べる"
        logs=screen.experiment(self.root,tree,spec,"repo")["observations"]["problem"]["frames"][-1]["logs"]
        for k in ("problem","control"):spec[k]["logs"]=logs
        # The text is read before the notice has changed it, and the timers go on to change it.
        spec["problem"].update(expected="loadfailed",failure="loadidle")
        spec["control"]["expected"]="loadidle"
        early=screen.experiment(self.root,tree,spec,"repo")
        self.assertEqual(early["state"],"問題を観測")
        self.assertEqual(early["after_timers"],{"problem":{"ms":300,"same":False,"after":"load"},
                                                "control":{"ms":300,"same":False,"after":"loadfailed"}})
        self.assertEqual(screen._timing(early),"　タイマーが動く前の画面で判定。problem 側　300 ミリ秒進めると観測は \"load\" に変わります"
                         "　control 側　300 ミリ秒進めると観測は \"loadfailed\" に変わります")
        # What is observed here does not depend on those timers, so nothing is added to the result.
        spec["observe"]="requests.length"
        spec["problem"].update(expected=2,failure=1)
        spec["control"]["expected"]=1
        steady=screen.experiment(self.root,tree,spec,"repo")
        self.assertEqual(steady["state"],"問題を観測")
        self.assertEqual(steady["after_timers"],{k:{"ms":300,"same":True} for k in ("problem","control")})
        self.assertEqual(screen._timing(steady),"")
        # The earlier version is run for comparison only and is not measured.
        self.assertNotIn("after_timers",screen.experiment(self.root,tree,spec,"before"))
        # A call left unanswered is what a declared wait is for. Nothing is moved.
        card=plan()
        for k in ("problem","control"):
            card[k]["scenario"]["steps"].pop()
            card[k]["pending"]="応答前の表示を調べる"
            card[k]["expected"]="loadstart"
        card["problem"]["failure"]="load"
        self.assertNotIn("after_timers",screen.experiment(self.root,tree,card,"repo"))

    def test_declared_wait_says_when_the_clock_could_not_be_moved(self):
        spec=plan()
        for k in ("problem","control"):spec[k]["pending"]="表示の直後を調べる"
        once=dict(timers=1,waits=[{"ms":5,"every":0}])
        result=observed(spec,final("load",**once),final("loaderror",**once),final("load",**once))
        self.assertEqual(result["after_timers"],{k:{"known":False} for k in ("problem","control")})
        self.assertIn("problem 側　進めた後の観測は確かめられていません",screen._timing(result))
        # A repeating timer never runs out, so there is nothing to move.
        loop=dict(timers=1,waits=[{"ms":40,"every":40}])
        self.assertNotIn("after_timers",observed(spec,final("load",**loop),final("loaderror",**loop),final("load",**loop)))

    def test_same_result_before_needs_a_control_that_shows_something_else(self):
        self.submit()
        # The control shows something else, and the earlier version gives the same two results.
        # That contradicts "new in this change", so the check stops.
        told=plan()
        for k in ("problem","control"):told[k]["scenario"]["props"]["silent"]=False
        told["control"]["scenario"]["steps"].pop()
        told["control"]["pending"]="応答前の表示を調べる"
        told["problem"].update(expected="loadfailed",failure="loaderror")
        told["control"]["expected"]="loadstart"
        said=t.send("probe",self.key,"chat-1",stdin=told)
        self.assertIn("判定できず　変更前の観測が提出内容と異なります。",said)
        self.assertEqual(json.loads(t.send("evidence",self.key,"chat-1"))[-1]["proof"]["comparison"],"以前から")
        # The control is expected to show what the failure shows. A version without the feature
        # gives that result too, so the earlier run is kept as a fact and settles nothing.
        flat=plan()
        for k in ("problem","control"):flat[k]["scenario"]["steps"]=[]
        flat["problem"].update(expected="loaderror",failure="loadstart")
        flat["control"]["expected"]="loadstart"
        said=t.send("probe",self.key,"chat-1",stdin=flat)
        self.assertIn("条件付き再現",said)
        self.assertIn("比較不可　変更前の制約 "+evidence.SAME_AS_CONTROL,said)
        proof=json.loads(t.send("evidence",self.key,"chat-1"))[-1]["proof"]
        self.assertEqual((proof["before"]["state"],proof["comparison"]),("問題を観測","比較不可"))
        self.assertEqual(proof["comparison_reason"],evidence.SAME_AS_CONTROL)
        view=t.send("next",self.key)
        self.assertIn("変更（資料上の見立て）",view)
        self.assertIn("変更前の制約 変更前も観測は同じ。",view)


if __name__=="__main__":
    unittest.main()
