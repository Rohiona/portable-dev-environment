"""Exercise the closed and reopened review database with local fixtures only."""

import json
import unittest

import test_cli as cli
from prreview.core import load
from prreview import contract_graph, contract_report, graph_projection


class Projection(unittest.TestCase):
    def test_same_text_is_not_enough_for_ambiguous_pairs(self):
        def port(at, state):
            point = dict(file="a.tsx", line=at, start=at, end=at)
            return dict(receiver="f", role="jsx", name="Choice", field="active", index=0, owner=None,
                        fingerprint="true", scope=["Render"], state=state, changed=True, value="true",
                        type="boolean", optional=False, declared=point, actual=point, parameter=point,
                        id=str(at), uses=[] if state=="unread" else [point])
        facts = {}
        for rev, rows in (("before", [port(1,"read"),port(2,"read")]), ("repo",[port(3,"unread")])):
            symbol = dict(id="f", name="Choice", params=[], conditions=[], returns="", changed=False, parent=None)
            facts[rev] = dict(points=[], routes=[], contracts=dict(symbols=[symbol], ports=rows))
        pair = graph_projection.project({"impact":{}}, facts)
        for g in pair:
            idx = contract_graph.Index(g)
            rows, _ = idx.ports(set(idx.by_kind["port"]))
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(next(iter(rows.values()))), 2 if g.rev=="before" else 1)

    def test_unknown_input_has_no_claim(self):
        item = dict(guards=[dict(samples=[dict(input=None, allowed=[False,None,False])])],
                    requests=[],tests=dict(shapes=[]))
        self.assertFalse(list(contract_report.questions(dict(repo=item,losses=[]))))


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "Install the optional graph runtime before testing the native join")
class Roundtrip(unittest.TestCase):
    def test_one_change_one_missing_field_and_direct_assertions_only(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        src = cli.REPO / "src"
        (src / "controls.tsx").write_text("""
type Props = { message?: boolean, value: number }
export function Old({message: error, value}:Props) { return <button disabled={error}>{value}</button> }
export function New({value}:Props) { return <button>{value}</button> }
export function Wrapped({value,...other}:Props) { return <Old value={value} {...other} /> }
""")
        view = src / "view.tsx"
        view.write_text("""
import {Old, New, Wrapped} from './controls'
export function Field() {return <Old message={true} value={1} />}
export function Other() {return <Old message={true} value={1} />}
export function Ambiguous() {return <><Old message={true}/><Old message={true}/></>}
export const mode = (v:number) => v > 0 ? 1 : 0
""")
        cli.git("add","--","src/controls.tsx","src/view.tsx")
        cli.git("commit","-q","-m","controls")
        view.write_text(view.read_text().replace("Field() {return <Old","Field() {return <New")
                        .replace("Other() {return <Old","Other() {return <Wrapped")
                        .replace("<><Old message={true}/><Old message={true}/>", "<><New message={true}/>")
                        .replace("v > 0", "v >= 0"))
        (src / "view.spec.ts").write_text("""
import {mode as selected} from './view'
test('observed', () => expect(selected(2)).toBe(1))
test('unrelated', () => { selected(0); expect(2).toBe(2) })
test.skip('skip', () => expect(selected(-1)).toBe(0))
""")
        (src / "save.ts").write_text("""
function valid(n:unknown){return typeof n==="number" && Number.isInteger(n) && n > 0}
export function submit(units:unknown){
 if(!valid(units)) return
 return fetch('/example',{method:'POST',body:JSON.stringify({units})})
}
""")
        endpoint = cli.REPO / "app/example"
        endpoint.mkdir(parents=True)
        (endpoint / "route.ts").write_text("""
function permitted(n:unknown){return n===null || Number.isFinite(n)}
function required(n:unknown){return typeof n==="number" && n > 0}
function save(n:unknown){
 if (!required(n)) return
 return n
}
export async function POST(req: Request) {
 const data=await req.json()
 if(!permitted(data.units)) return
 return save(data.units)
}
""")
        cli.git("add","--","src/view.tsx","src/view.spec.ts","src/save.ts","app/example/route.ts")
        cli.git("commit","-q","-m","new controls")
        key = cli.send("start","--graph","--base","HEAD~","--repo",cli.REPO,"--brief").split()[0]
        db = json.loads(cli.send("graph",key,"--json"))["contracts"]
        self.assertEqual(len(db["losses"]),1)
        self.assertEqual(db["losses"][0]["repo"]["scope"],["Field"])
        self.assertEqual(db["before"]["tests"]["direct"],0)
        data = db["repo"]
        self.assertEqual(data["tests"]["calls"],3)
        self.assertEqual(data["tests"]["skipped"],1)
        self.assertEqual(data["tests"]["direct"],1)
        self.assertFalse(data["tests"]["run"])
        self.assertEqual(data["guards"][0]["status"],"条件差あり")
        self.assertIn(dict(input=None, allowed=[False,True,False]), data["guards"][0]["samples"])
        context = cli.send("context",key,"contracts")
        self.assertIn("直接比較 1件",context)
        new = [q for q in load(cli.RUNS/key/"input/plan.json")["questions"] if q["kind"]=="境界の制約"]
        self.assertEqual(len(new),2)
        self.assertIn("message",new[0]["title"])
        self.assertIn("units",new[1]["title"])
        self.assertIn("拒否 → 通過 → 拒否",new[1]["fact"])


if __name__ == "__main__":
    unittest.main()
