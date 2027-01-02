"""Whole-graph integration: two snapshots, a moved UI gate and unchanged persistence code."""
from pathlib import Path
import re
import json
import unittest

import test_cli as cli
from nine_fixture import views
from prreview import graph, nine, sequence, whole
from prreview.core import load

BASE = """import React, {useEffect} from "react"
import {atom, useAtom, useSetAtom} from "jotai"
const usePolicy=()=>window.navigator.onLine
const useSecond=()=>window.devicePixelRatio
const chosen=atom({}), queue=atom({}), stray=atom({})
const ticket=()=>({kind:'amber'})
const updateTag=()=>({action:'revise'})
const enqueue=atom(null,(read,write,delta)=>{
  write(queue,(old)=>{const r=read(chosen); return {actions:[updateTag()], delta, r}})
})
const apply=(x)=>{switch(x.action){case 'revise': return true}}
const inspect=(event)=>{if (event.kind==='amber') throw Error("unsupported")}
function Send(){
 const flag=usePolicy()
 const [event]=useAtom(queue)
 const send=()=>{if(flag){inspect(event)}else{apply(event)}}
 useEffect(()=>{setTimeout(()=>send(),10)},[event])
}
function Picker(){
 const commit=useSetAtom(enqueue)
 const edit=useSetAtom(chosen)
 const push=(item)=>{commit(item)}
 return <div><button onClick={()=>push(ticket())}>new</button>
 <button onClick={()=>edit(x=>({...x,detail:1}))}>edit</button></div>
}
function Write(){
 const put=useSetAtom(enqueue)
 const change=(cb)=>{put(cb)}
 return <input onChange={v=>change(prev=>({...prev,detail:v}))}/>
}
"""

# Each independent module uses the same identifiers. A name-only join would link
# a different module's action, guard, consumer or state.
BOTH = ("reject", "skip")
CASES = {
    "direct": ([], BOTH),
    "renamed": ([("usePolicy", "modeFromFlags"), ("amber", "blue")], BOTH),
    "retained": ([], ()),
    "other_mode": ([("flag=usePolicy()", "flag=useSecond()")], ()),
    "other_value": ([("event.kind==='amber'", "event.kind==='green'")], ("skip",)),
    "other_field": ([("event.kind", "event.tone")], ("skip",)),
    "other_store": ([("useAtom(queue)", "useAtom(stray)")], ()),
    "neighbour": ([("()=>push(ticket())", "()=>{push({});ticket()}")], ("skip",)),
    "handled": ([("inspect(event)}else", "inspect(event);apply(event)}else")], ("reject",)),
    "wrong_command": ([("case 'revise'", "case 'hide'")], ("reject",)),
    "no_throw": ([('throw Error("unsupported")', "return")], ("skip",)),
    "unrelated_edit": ([("read(chosen)", "read(stray)")], ("reject",)),
    "no_subscription": ([("},[event])", "},[])")], ()),
    "negative_check": ([("event.kind===", "event.kind!==")], ("skip",)),
    "shadow": ([("function Send(){", "function Send(){const usePolicy=()=>true;")], ()),
    "hoisted": ([], ()),
}


def commit_cases(before):
    folder = cli.REPO / "modes"
    folder.mkdir(exist_ok=True)
    for name, (changes, _) in CASES.items():
        source = BASE
        if name == "hoisted":
            source += "function Layer(){return <Picker/>}\n"
        gate = "!active && " if before or name in ("retained", "hoisted") else ""
        target = "<Layer/>" if name == "hoisted" and not before else "<Picker/>"
        source += "function Screen(){const active=usePolicy(); return " + gate + target + "}\n"
        for a, b in changes:
            source = source.replace(a, b)
        (folder / (name + ".tsx")).write_text(source)
    (folder / "names.json").write_text('{"caption":"first"}\n' if before else '{"caption":"second"}\n')
    cli.git("add", "--", "modes")
    cli.git("commit", "-qm", "before" if before else "after")


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "install pinned graph runtime")
class WholeIntegration(unittest.TestCase):
    def setUp(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)

    def test_moved_guard_exactly_one_question_per_path(self):
        commit_cases(True)
        commit_cases(False)
        first = cli.send("start", "--graph", "--brief", "--repo", cli.REPO, "--base", "HEAD~")
        key = first.split()[0]
        run = cli.RUNS / key
        plan = load(run / "input/plan.json")
        full = graph.expand(run)
        self.assertEqual(plan, graph.compact(full))
        self.assertEqual(plan["graph"]["schema"], 8)
        self.assertEqual(len(nine.labels(plan)), 10)
        self.assertEqual(len(nine.ids(plan)), 10 * (len(sequence.schedule(plan))-1))
        report = full["graph"]["whole"]
        self.assertNotIn("whole", plan["graph"])  # detailed AST paths stay on disk
        self.assertGreater(report["counts"]["nodes"], 1000)
        self.assertGreaterEqual(report["stats"]["repo"]["jsonFiles"], 1)
        self.assertEqual(report["counts"]["changedLines"], dict(repo=16,before=16))
        self.assertIn("先の問い", cli.send("context", key, "Q1", result=2))
        self.assertIn("全体", cli.send("context", key, "whole"))
        self.assertEqual(len(report["records"]), sum(len(wanted) for _, wanted in CASES.values()))
        for name, (_, wanted) in CASES.items():
            with self.subTest(case=name):
                found = []
                for r in report["records"]:
                    if not any("/modes/" + name + ".tsx:" in t["ref"] for t in r["trace"]):
                        continue
                    found.append("reject" if "拒否" in r["question"]["ask"] else "skip")
                    self.assertTrue(all("/modes/" + name + ".tsx:" in t["ref"] for t in r["trace"]))
                    self.assertIn(whole.question_id(plan, r["id"]), sequence.schedule(plan))
                    self.assertIn("変更外", whole.details(full, r["id"]))
                self.assertCountEqual(found, wanted)

    def test_untouched_handler_and_rejection_in_different_file(self):
        src = cli.REPO / "src"
        (src / "actions.tsx").write_text(BASE + "export {Picker,usePolicy}\n")
        screen = src / "screen.tsx"
        prefix = 'import {Picker,usePolicy} from "./actions"\n'
        screen.write_text(prefix+"export function View(){const hide=usePolicy();return hide?null:<Picker/>}\n")
        cli.git("add","src/actions.tsx","src/screen.tsx")
        cli.git("commit","-qm","before")
        screen.write_text(prefix+"export function View(){return <Picker/>}\n")
        cli.git("add","src/screen.tsx")
        cli.git("commit","-qm","after")
        first = cli.send("start","--repo",cli.REPO,"--base","HEAD~","--graph","--focus")
        key = first.split()[0]
        run = cli.RUNS / key
        plan = load(run/"input/plan.json")
        self.assertEqual(len(plan["extraction"]["cards"]),1)
        self.assertEqual(sum(q.get("kind") == "条件と更新先" for q in plan["questions"]),2)
        self.assertIn("actions.tsx:12",cli.send("context",key,"Q1"))
        # Two evidence files, one unchanged. Only the common reviewer owns this check.
        self.assertIn("kind=amber", cli.send("focus", key))
        self.assertNotIn("kind=amber", cli.send("focus", key, "E1"))
        # In ordered mode the new questions must be shown and evaluated individually.
        self.check_sequence()
        (run/"input/repo/src/actions.tsx").write_text("// changed\n")
        self.assertIn("根拠ファイル", cli.send("graph",key,result=2))

    def check_sequence(self):
        opening = cli.send("start", "--repo", cli.REPO, "--base", "HEAD~", "--graph", "--brief")
        key = opening.split()[0]
        plan = load(cli.RUNS / key / "input/plan.json")
        token = re.compile(r"受付符号 ([0-9a-f]{16})")
        first = whole.question_id(plan, "Q1")
        current = cli.send("submit", key, stdin=dict(turn=token.search(opening)[1],
                                                      about=dict(change="表示の制限を変更", know=[])))
        for item in sequence.schedule(plan)[1:]:
            self.assertIn(f"今回の対象 {item}　", current)
            record = dict(result="未確認", note="実際の入力制約を確認できない。")
            payload = dict(turn=token.search(current)[1], views=views(item))
            if item.startswith("E"):
                payload["reviews"] = {item: record}
                self.assertIn("先の問い", cli.send("context", key, "Q1", result=2))
            else:
                payload["checks"] = [dict(record, id=item)]
            if item == first:
                self.assertIn("actions.tsx:12", cli.send("context", key, "Q1"))
                self.assertIn("先の問い", cli.send("context", key, "Q2", result=2))
                incomplete = dict(payload["views"][item])
                del incomplete["J"]
                self.assertIn("未提出 J", cli.send("submit", key, result=2,
                                             stdin=dict(payload, views={item: incomplete})))
                self.assertEqual(token.search(cli.send("resume", key))[1], payload["turn"])
            current = cli.send("submit", key, stdin=payload)
        cli.send("finish", key)
        data = json.loads(cli.send("list", key, "--json"))
        self.assertEqual(data["viewProgress"]["recorded"], len(nine.ids(plan)))
        self.assertEqual([q["id"] for q in data["questions"]],
                         [f"問い{i+1}" for i in range(len(plan["questions"]))])
        self.assertIn("Q2", cli.send("context", key, "Q2"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
