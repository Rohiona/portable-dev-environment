"""Synthetic revision pairs only. No checkout, network or model."""

from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import core, impact, impact_graph, impact_partition, impact_temporal


class Groups(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for folder in ("before", "repo", "scan"):
            (self.root / folder).mkdir()

    def test_three_stages_and_unassigned_deletion(self):
        old = """function show(x: number) { return x }
function run(x: number) {
  const valid = x > 0 && x < 10
  if (valid) show(x)
}
function other(x: number) {
  const valid = x > 0 && x < 10
  if (valid) show(x)
}
"""
        for side, text in (("before", old), ("repo", old.replace("< 10", "< 20", 1))):
            (self.root / side / "main.ts").write_text(text)
        (self.root / "before/removed.ts").write_text("// unused\n")
        (self.root / "repo/added.ts").write_text("export interface Result { value: string }\n")
        files = [dict(path="main.ts", before=[3], repo=[3]), dict(path="removed.ts", before=[1], repo=[]),
                 dict(path="added.ts", before=[], repo=[1])]
        source, output = self.root / "spec.json", self.root / "scan"
        core.atomic(source, dict(root=str(self.root), files=files))
        core.run_child(["node", core.ENGINE / "impact/scan.cjs", source, output], env=core.node_env())
        result = impact.assemble(self.root, output)
        self.assertEqual(result, impact.assemble(self.root, output))
        self.assertEqual(result["counts"]["rows"], 2)
        self.assertEqual(result["counts"]["dry"], 1)
        self.assertEqual(result["dry"][0]["kind"], "drift")
        self.assertIn("DRY比較", result["groups"][0]["text"])
        for axis, groups in result["stages"].items():
            self.assertEqual(sorted(n for g in groups for n in g["members"]), [1, 2])
            self.assertEqual(len(groups), 1 if axis == "temporal" else 2)
            for group in groups:
                self.assertEqual(len(group["edges"]), len(group["members"]) - 1)
        refs = {ref for g in result["groups"] for ref in g["refs"]}
        self.assertTrue({"before/main.ts:3", "repo/main.ts:3", "repo/added.ts:1", "before/removed.ts:1"} <= refs)
        self.assertTrue(any(g["ref"] == "before/removed.ts:1" for g in result["gaps"]))
        self.assertTrue(any(e["ref"] == "repo/added.ts:1" for e in result["extras"]))
        for group in result["groups"]:
            self.assertTrue(group["refs"])
            self.assertNotIn(str(self.root), group["text"])
            for n in re.findall(r"［([0-9]+)］", group["text"]):
                self.assertTrue(1 <= int(n) <= len(group["refs"]))
        core.atomic(output / "units-repo.json", [])
        with self.assertRaises(core.Problem):
            impact.assemble(self.root, output)

    def test_ref_must_exist_in_the_snapshot(self):
        (self.root / "repo/real.ts").write_text("ok\n")
        (self.root / "before/link.ts").symlink_to(self.root / "repo/real.ts")
        sources = impact.Sources(self.root, [])
        for side, name, n in (("repo", "real.ts", 2), ("repo", "real.ts", 0), ("before", "link.ts", 1),
                              ("repo", "/real.ts", 1), ("before", "../repo/real.ts", 1)):
            with self.subTest(name=name, n=n), self.assertRaises(core.Problem):
                sources.ref(side, dict(file=name, line=n))

    def test_shared_input_and_unrelated_call_do_not_become_affected(self):
        nodes = [dict(id=i, focus=True) for i in range(6)]
        graph = dict(units=nodes, edges=[
            (0, 1, "値:x", None), (0, 2, "値:x", None),
            (1, 3, "引数", "first"), (3, 4, "戻り値", "first"), (3, 5, "戻り値", "second")
        ])
        changes = {i: dict(kind="direct" if i == 1 else "same", why="test", peer=i) for i in range(6)}
        state = impact_graph.route(graph, changes)
        self.assertEqual(state["support"][0], [0, 1])
        self.assertEqual(state["classified"][4]["path"], [1, 3, 4])
        self.assertEqual([state["classified"][i]["tag"] for i in (0, 2, 5)], ["other"] * 3)
        self.assertTrue(impact_graph.route(graph, changes, cutoff=2)["limits"]["depth"])

    def test_removed_dependency_keeps_the_old_path(self):
        def unit(i, role):
            return dict(id=i, focus=True, scopeKey=role, sig=role, normal=role, surface=role,
                        guard=[], normalGuard=[])

        old = dict(units=[unit(0, "deleted"), unit(1, "read")], edges=[(0, 1, "値:x", None)])
        new = dict(units=[unit(0, "read")], edges=[])
        before, after = impact_graph.analyse(old, new)
        self.assertEqual(before["classified"][1]["path"], [0, 1])
        current = after["classified"][0]
        self.assertEqual((current["tag"], current["path"], current["opposite"]), ("impact", [], [0, 1]))

    def test_repeated_roles_require_two_unique_unchanged_lines(self):
        left = [dict(key="same", members=[1])]
        right = [dict(key="same", members=[2]), dict(key="second", members=[3])]
        index = {i: dict(site=dict(line=1 if i != 3 else 8, end=7 if i != 3 else 13)) for i in (1, 2, 3)}
        stable = [(2, 2, "work()"), (3, 3, "// note"), (4, 4, "again()"), (5, 5, "again()")]
        self.assertFalse(list(impact_partition.match_overlap(left, right, index, stable)))
        stable.append((6, 6, "end()"))
        matches = list(impact_partition.match_overlap(left, right, index, stable))
        self.assertEqual(matches, [(left[0], right[0], [(2, 2), (6, 6)])])

    def test_dry_excludes_synchronized_edits_and_reports_uncertainty(self):
        def flow(shape, ambiguous=False):
            return {"routes": [dict(shape=shape, sourceId=k, rootName="value", origin=k, touched=True,
                                    branch="true", callee="save", calleeLocal="lib@1", comparisons=2,
                                    ambiguous=ambiguous, hops=[dict(at=dict(start=1))]) for k in ("a", "b")]}

        self.assertEqual(impact_temporal.compare(flow("A"), flow("B"))[0]["kind"], "aligned")
        self.assertEqual(impact_temporal.compare({"routes": []}, flow("A"))[0]["kind"], "repeat")
        self.assertEqual(impact_temporal.compare(flow("A"), {"routes": []})[0]["kind"], "unpaired")
        self.assertEqual(impact_temporal.compare({"routes": []}, flow("A", True))[0]["kind"], "unpaired")


if __name__ == "__main__":
    unittest.main()
