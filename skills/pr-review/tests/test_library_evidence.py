"""Exercise the frozen graph → ordered card handoff against local packages only."""
import json
import unittest

import test_cli as cli
from prreview import graph, library_evidence, sequence, test_targets
from prreview.core import load


class Selection(unittest.TestCase):
    @staticmethod
    def group(key="Lib1"):
        blocks = [dict(sourceMap=False,path="index.js",lo=1,hi=1,member="open",via="",
                       text="a"*100,condition=condition) for condition in ("mode","!(mode)")]
        return dict(id=key,card="E1",version="1",spec="driver",owner="main.ts",file="main.ts",
                    calls=[dict(member="open",line=2)],digest="stored",side="repo",blocks=blocks,gaps=[])

    def test_branch_pairs_cannot_be_split_by_inline_limit(self):
        row = self.group()
        card = dict(id="E1",libraries=[dict(body="x"*3800)])
        library_evidence.present(dict(rows=[row]),dict(cards=[card]))
        self.assertEqual(card["libraries"][1]["body"],"")
        self.assertIn("省略",card["libraries"][1]["title"])

    def test_repeated_excerpts_keep_every_reference(self):
        card = dict(id="E1")
        rows = [self.group(),self.group("Lib2")]
        library_evidence.present(dict(rows=rows),dict(cards=[card]))
        first, second = card["libraries"]
        self.assertIn("条件 mode",first["body"])
        self.assertIn("条件 !(mode)",first["body"])
        self.assertEqual(second["body"],"")
        self.assertIn("Lib2",second["title"])


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "install the pinned graph runtime")
class Delivery(unittest.TestCase):
    def setUp(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        self.app = cli.REPO / "src/panel.ts"
        self.entry = cli.REPO / "node_modules/adapter/index.js"
        self.entry.parent.mkdir(parents=True)
        self.entry.with_name("package.json").write_text(json.dumps(dict(name="adapter", version="2.1.0")))
        self.entry.write_text("""
throw Error("Do not execute this package")
export default class Remote {
  async connect() {
    const value = await acquire()
    if (this.closed) {
      value.release()
      return
    }
    this.value = value
  }
  close() { this.closed = true }
  unused() { return 'never copy full module' }
}
""")
        self.lock = cli.REPO / "package-lock.json"
        self.commit("2.0.0", "return session.connect()")
        self.commit("2.1.0", "const task = session.connect(); session.close(); return task")

    def commit(self, version, statement):
        self.app.write_text('import Client from "adapter"\nexport function run(){\n'
                            '  const session = new Client()\n  ' + statement + '\n}\n')
        self.lock.write_text(json.dumps(dict(lockfileVersion=3, packages={
            "": {}, "node_modules/adapter": {"version":version}})))
        cli.git("add", "--", "src/panel.ts", "package-lock.json")
        cli.git("commit", "-q", "-m", version)

    def test_external_branch_reaches_the_ordered_card_only_for_matching_revision(self):
        opening = cli.send("start","--repo",cli.REPO,"--base","HEAD~","--graph","--brief")
        key = opening.split()[0]
        run = (cli.RUNS/key).resolve()
        turn = opening.split("受付符号 ")[-1][:16]
        self.assertIn("先のカード", cli.send("context",key,"Lib1",result=2))
        prompt = cli.send("submit",key,stdin=dict(turn=turn,about=dict(change="接続を終了する。",know=[])))
        plan = load(run/"input/plan.json")
        for term in ("Lib1", "adapter@2.1.0", "session.close()", "value.release()", "this.closed"):
            self.assertIn(term,prompt)
        self.assertNotIn("never copy",prompt)
        self.assertNotIn(str(cli.REPO),prompt)
        self.assertEqual(sequence.schedule(plan)[1],"E1")
        self.assertEqual(plan["extraction"]["coverage"]["viewCount"],10*len(plan["extraction"]["cards"])+10*len(plan["questions"]))
        # Later filesystem changes cannot affect an active review.
        self.entry.write_text('throw Error("changed after capture")')
        frozen = graph.expand(run)
        self.assertEqual(graph.compact(frozen),plan)
        report = frozen["graph"]["libraries"]
        new,old = report["rows"]
        self.assertEqual(new["side"], "repo")
        self.assertEqual([s["line"] for s in new["calls"]], [3,4,4])
        self.assertEqual(old["side"],"before")
        self.assertFalse(old["blocks"])
        self.assertTrue(old["gaps"])
        self.assertIn("value.release()",cli.send("context",key,"Lib1"))
        self.assertNotIn("value.release()",cli.send("context",key,"Lib2"))
        self.assertIn("外部実装",cli.send("context",key,"libs"))
        self.assertIn("value.release()",cli.send("brief",key))
        item = dict(kind="指摘", body=dict(refs=["repo/src/panel.ts:4"]))
        tests = test_targets.render(run, dict(X={"item":item}), "item")
        self.assertIn("Lib1", tests)
        self.assertIn("依存は実物", tests)

    def test_changed_caller_uses_one_unchanged_local_wrapper(self):
        wrapper = cli.REPO / "src/network.ts"
        wrapper.write_text('import Service from "adapter"\n'
                           'export function load(){ return new Service().connect() }\n'
                           'export function unrelated(){ return new Service().unused() }\n')
        cli.git("add","--","src/network.ts")
        cli.git("commit","-qm","unchanged wrapper")
        self.app.write_text('import {load} from "./network"\nexport const task = load()\n')
        cli.git("add","--","src/panel.ts")
        cli.git("commit","-qm","caller")
        key = cli.send("start","--repo",cli.REPO,"--base","HEAD~","--graph","--focus").split()[0]
        rows = graph.verify(cli.RUNS/key)["libraries"]["rows"]
        wrapped, = [r for r in rows if r["owner"] != r["file"]]
        self.assertEqual(wrapped["file"],"src/network.ts")
        self.assertEqual(wrapped["owner"],"src/panel.ts")
        self.assertTrue(all(c["via"]["line"] == 2 for c in wrapped["calls"]))
        self.assertIn("connect",[x["member"] for x in wrapped["calls"]])
        self.assertNotIn("unused",[x["member"] for x in wrapped["calls"]])
        prompt = cli.send("focus",key,"E1")
        self.assertIn("src/network.ts 経由",prompt)
        self.assertIn("value.release()",prompt)

    def test_missing_installation_is_visible_and_never_executes_package(self):
        self.entry.rename(self.entry.with_suffix(".old"))
        key = cli.send("start","--repo",cli.REPO,"--base","HEAD~","--graph","--focus").split()[0]
        self.assertIn("実装未確認",cli.send("context",key,"E1"))
        self.assertIn("実装未確認",cli.send("focus",key,"E1"))
        report=graph.verify(cli.RUNS/key)["libraries"]
        self.assertTrue(all(not r["blocks"] and r["gaps"] for r in report["rows"]))


if __name__ == "__main__":
    unittest.main()
