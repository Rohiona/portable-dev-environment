"""Verify entry selection on a frozen return-use trace, with varied human citations."""
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import core, entry_slice, evidence


VIEW = """export function View({record}) {
  const code = record.tag
  return <Child code={code} />
}
export function Child({code}) {
  const visible = classify(code) !== "hidden"
  useEffect(() => {
    if (classify(code) === "hidden") return
    notify(code)
  }, [code])
  return visible ? <span/> : null
}
"""


class EntryBinding(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name).resolve()
        self.tree = {"repo": {}}
        self.add("src/View.tsx", VIEW)
        self.add("src/Other.tsx", VIEW)
        self.item = dict(id="chat-1", kind="指摘", body=dict(kind="指摘", refs=[]))
        self.journal = self.run / "review/chat/out.jsonl"
        self.journal.parent.mkdir(parents=True)
        core.log(self.journal, dict(self.item, t="finding", key="first"))
        core.log(self.journal, dict(t="check", id="問い1", findings=["first"]))
        self.plan = dict(slices=[], questions=[dict(
            category="return-use", pairs=[["public", "unset"]], trace=[]
        )])
        self.site("src/View.tsx")

    def add(self, file, text):
        core.atomic(self.run / "input/repo" / file, text)
        b = text.encode()
        self.tree["repo"][file] = hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest()

    def site(self, file, offset=0):
        def ref(line):
            return f"repo/{file}:{line + offset}"

        sid = "S" + str(len(self.plan["slices"]) + 1)
        self.plan["questions"][0]["trace"].append(dict(
            ref=ref(6), scope=ref(5) + "-" + str(12 + offset), sliceId=sid
        ))
        row = dict(
            id=sid, ref=ref(6),
            inputs=[dict(ref=ref(3), kind="JSX の呼び出し元"), dict(ref=ref(2), kind="定数の宣言")],
            routes=[dict(value=v, via=[ref(6), ref(8)], ends=[
                dict(ref=ref(9), label="notify", kind="呼出候補")
            ]) for v in ("unset", "public")],
        )
        self.plan["slices"].append(row)
        return row

    def resolve(self, *lines):
        self.item["body"]["refs"] = [f"repo/src/View.tsx:{n}" for n in lines]
        path = self.run / "input/plan.json"
        core.atomic(path, self.plan)
        info = dict(artifacts={path.name: core.digest(path.read_bytes())})
        return entry_slice.resolve(self.run, info, self.tree, self.item)

    def test_alternative_guard_or_only_one_line_still_requires_parent(self):
        for refs in [("6-9",), ("8-10",), (6,), (8,), (9,), (11,), (3,)]:
            with self.subTest(refs=refs):
                route = self.resolve(*refs)
                self.assertIsNotNone(route)
                self.assertEqual((route["entry"], route["decision"], route["sink"]), ("View", 6, 9))

    def test_citing_one_of_two_shared_operations_never_picks_it_silently(self):
        for route in self.plan["slices"][0]["routes"]:
            route["ends"].append(dict(ref="repo/src/View.tsx:11", label="also", kind="呼出候補"))
        with patch.object(entry_slice, "run_child") as child:
            self.assertIn("複数", self.resolve("6-9")["gap"])
            child.assert_not_called()

    def test_other_consumer_does_not_inherit_the_requirement(self):
        self.site("src/Other.tsx")
        self.assertEqual(self.resolve(8)["file"], "src/View.tsx")
        self.plan["slices"][0]["routes"][0]["ends"].clear()
        self.assertIsNone(self.resolve(8))

    def test_two_consumers_of_the_same_operation_in_one_file(self):
        self.add("src/View.tsx", VIEW + VIEW.replace("View", "Panel").replace("Child", "Row"))
        self.site("src/View.tsx", offset=len(VIEW.splitlines()))
        self.assertEqual(self.resolve(8)["entry"], "View")
        self.assertEqual(self.resolve(20)["entry"], "Panel")
        self.assertIn("複数", self.resolve(8, 20)["gap"])

    def test_unrelated_lines_in_a_relevant_file_do_not_disable_the_check(self):
        self.add("src/View.tsx", VIEW + "export const size = 3")
        self.assertIn("対応づけ", self.resolve(13)["gap"])

    def test_unlinked_finding_does_not_acquire_a_route(self):
        core.log(self.journal, dict(t="check", id="問い1", findings=[]))
        self.assertIsNone(self.resolve("6-9"))

    def test_ui_cannot_skip_entry_by_citing_only_guard_and_call(self):
        self.resolve("8-9")
        info = {"artifacts": {}}
        for name, value in (("plan.json", self.plan), ("tree-id.json", self.tree)):
            path = self.run / "input" / name
            core.atomic(path, value)
            info["artifacts"][name] = core.digest(path.read_bytes())
        case = {"ui": {"entry": "src/View.tsx", "symbol": "Child"}}
        with patch("prreview.screen.verify") as screen:
            state, note = evidence.evaluate(self.run, info, self.item, case, {})
            self.assertEqual(state, evidence.UNKNOWN)
            self.assertIn("View", note)
            screen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
