"""A declaration change outside a component and test setup outside a case."""

import json
import unittest

import test_cli as cli
from prreview.core import load
from prreview.shared_members import pairs


class SharedScope(unittest.TestCase):
    def test_require_change_and_existing_consumer(self):
        def entry(token, n=3):
            return dict(component="Badge", object="design", field="frame", prop="show",
                        fingerprint=token, id=token, site=dict(file="part.tsx"), changedLines=[5],
                        callers=[dict(site=dict(file="caller.tsx",line=i),certainty="conditional",
                                      changed=i == 0) for i in range(n)])
        self.assertEqual(len(pairs([entry("a")], [entry("b")])),1)
        self.assertFalse(pairs([entry("a")], [entry("a")]))
        self.assertFalse(pairs([], [entry("b")]))
        self.assertFalse(pairs([entry("a")], [entry("b", 1)]))
        self.assertFalse(pairs([entry("a"),entry("x")], [entry("b")]))
        unknown=entry("b")
        for c in unknown["callers"]:
            c["certainty"]="unknown"
        self.assertFalse(pairs([entry("a")],[unknown]))


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "Install the optional graph runtime before testing the native join")
class ReadBack(unittest.TestCase):
    def test_member_and_dynamic_loader_are_preserved_after_read(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        src = cli.REPO / "src"
        ui = src / "panel.tsx"
        ui.write_text("""export function Badge({show}: {show?:boolean}) {
  return <div>{show && <span style={styles.frame} />}</div>
}
const styles = {
  frame: {padding: 1},
}
""")
        (src/"old.tsx").write_text("""import {Badge} from './panel'
export const Two = () => <><Badge show/><Badge show={false}/><Badge show/></>
""")
        (src/"entry.ts").write_text("export function text(n:number){return String(n)}")
        cli.git("add","--","src/panel.tsx","src/old.tsx","src/entry.ts")
        cli.git("commit","-q","-m","baseline")
        ui.write_text(ui.read_text().replace("padding: 1","padding: 2"))
        (src/"entry.test.ts").write_text("""
const get = async () => {return import('./entry')}
describe('indirect', () => {
  let lib: typeof import('./entry')
  beforeEach(async () => {lib = await get()})
  it('cloned result', () => {
    const parsed = new Holder(lib.text(2))
    expect(parsed.details.get('value')).toBe('2')
    expect(1).toBe(1)
  })
  it('use', () => expect(lib.text(3)).toBe('3'))
})
""")
        cli.git("add","--","src/panel.tsx","src/entry.test.ts")
        cli.git("commit","-q","-m","change")
        key = cli.send("start","--graph","--base","HEAD~","--repo",cli.REPO,"--brief").split()[0]
        data = json.loads(cli.send("graph",key,"--json"))["contracts"]
        shared, = data["sharedChanges"]
        self.assertEqual(len(shared["sites"]),2)
        self.assertTrue(all(s["file"]=="src/old.tsx" for s in shared["sites"]))
        plan = load(cli.RUNS/key/"input/plan.json")
        question, = [q for q in plan["questions"] if q["kind"]=="共通設定の影響範囲"]
        self.assertEqual(question["sites"][0]["ref"],"repo/src/panel.tsx:5")
        self.assertIn("styles.frame", question["title"])
        checks=data["repo"]["tests"]
        self.assertEqual((checks["cases"],checks["dynamic"],checks["derived"],checks["direct"]),(2,2,1,0))
        self.assertFalse(checks["run"])
        self.assertIn("動的な読込",cli.send("context",key,"contracts"))


if __name__=="__main__":
    unittest.main()
