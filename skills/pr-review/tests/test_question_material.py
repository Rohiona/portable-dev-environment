"""Material for a question is bound to its recorded sites and path, not its title."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import contract_report, nine, question_material as material, shared_members
from prreview.core import Problem


def question(kind="差", **fields):
    return dict(kind=kind, title="同じ見出し", fact="処理の違い", ask="同じ結果になりますか。", **fields)


def show(groups):
    return "\n".join(s for _, _, parts in groups for s in parts)


class QuestionMaterial(unittest.TestCase):
    def test_sites_peers_and_registered_fallback(self):
        q = question(sites=[dict(ref="repo/a.ts:3")], peers=["repo/a.ts:3", "before/a.ts:4-6"],
                     declaration="repo/helper.ts:8", trail=["受取 → 送信"])
        full = dict(questions=[q, question()], extraction=dict(viewRefs={"問い1": ["repo/a.ts:3"],
                                                                       "問い2": ["repo/b.ts:4"]}))
        original = deepcopy(full)
        refs = []

        def excerpt(ref):
            refs.append(ref)
            return "" if "helper" in ref else "原文 " + ref

        groups = material.groups(full, 1, excerpt)
        self.assertEqual([kind for kind, _, _ in groups], ["question"])
        self.assertEqual(refs, ["repo/a.ts:3", "repo/helper.ts:8", "before/a.ts:4-6"])
        self.assertIn(q["fact"] + "\n受取 → 送信\n" + q["ask"], show(groups))
        self.assertIn("原文は未収録", show(groups))
        self.assertIn("原文 repo/b.ts:4", show(material.groups(full, 2, excerpt)))
        self.assertEqual(original, full)
        for number in (0, -1, 3, True):
            with self.assertRaises(Problem):
                material.groups(full, number, excerpt)

    def test_fact_only_uses_known_changed_file_anchors(self):
        q = question()
        q["fact"] = "（src/a.ts:10、別処理） 文字列 repo/unbound.ts:1"
        full = dict(graph=dict(schema=8), questions=[q, question("テストの保証範囲")], extraction=dict(coverage={}, cards=[
            dict(id="E1", questions=[1], file="src/a.ts", refs=["repo/src/a.ts:12"])]))
        nine.prepare(full)
        refs = []
        groups = material.groups(full, 1, refs.append)
        self.assertEqual(refs, ["repo/src/a.ts:10"])
        unknown = material.groups(full, 2, refs.append)
        self.assertEqual(unknown[0][0], "test")
        self.assertEqual(show(unknown), "処理の違い\n同じ結果になりますか。")
        self.assertTrue(groups[0][2])

    def test_trace_includes_old_branch_inputs_and_source_bound_endpoints(self):
        ref = "repo/src/a.ts:20"
        trace = dict(ref=ref, scope="repo/src/a.ts:15-36", tests=[20,21], sliceId="S1",
                     enters=[dict(value="missing", lines=["22-24"])])
        q = question("戻り値の扱い", trace=[trace], sites=[dict(ref=ref)])
        end = dict(ref="repo/src/leaf.ts:3", kind="呼出候補", label="write", conditional=True)
        route = dict(value="missing", via=["repo/src/peer.ts:4"], ends=[end], gaps=["再帰"])
        row = dict(id="S1", ref=ref, name="Read", declaration="repo/src/read.ts:3",
                   inputs=[dict(ref="repo/src/parent.ts:5", kind="入力")], routes=[route], gaps=["上限"],
                   before=dict(scope="before/src/a.ts:10-20", checks=[11], exits=[19],
                               calls=[dict(line=14,name="send")], gaps=[]))
        full = dict(questions=[q], slices=[row, dict(row, id="S2", declaration="repo/other.ts:2")])
        parts = material.groups(full, 1, lambda ref: "原文 " + ref)
        self.assertEqual([k for k, _, _ in parts], ["question", "trace"])
        text = show(parts)
        self.assertNotIn("other.ts", text)
        for at in ("repo/src/leaf.ts:3", "repo/src/peer.ts:4", "repo/src/parent.ts:5",
                   "repo/src/a.ts:20", "repo/src/a.ts:21", "repo/src/a.ts:22-24",
                   "before/src/a.ts:11", "before/src/a.ts:14", "before/src/a.ts:19"):
            self.assertEqual(text.count("原文 " + at), 1)
        self.assertIn("条件付き", text)
        self.assertIn("再帰", text)
        self.assertIn("上限", text)
        trace["ref"] = "repo/b.ts:9"
        text = show(material.groups(full, 1, str))
        self.assertNotIn("leaf.ts", text)
        self.assertIn("未特定", text)

    def test_whole_keeps_two_expressions_at_one_line_and_excludes_unrelated_record(self):
        same = "repo/view.tsx:4"
        q = question("条件と更新先", sites=[dict(ref=same)])
        other = dict(q, sites=[dict(ref="repo/other.ts:1")])
        target = dict(question=q, oldCallerObserved=False, trace=[
            dict(ref=same, changed=True, code="allow(frame)", kind="CallExpression"),
            dict(ref=same, changed=False, code="save(frame)", kind="CallExpression")])
        records = [dict(question=other, trace=[]), target]
        full = dict(questions=[q], graph=dict(whole=dict(records=records)))
        groups = material.groups(full, 1, lambda _: self.fail("already present"))
        self.assertEqual(groups[1][0], "whole")
        for text in ("allow(frame)", "save(frame)", "旧画面", "変更外"):
            self.assertIn(text, show(groups))
        self.assertNotIn("other.ts", show(groups))
        records.append(target)
        with self.assertRaises(Problem):
            material.groups(full, 1, str)

    def test_guard_constraints_and_shared_settings_callers(self):
        def site(n):
            return dict(file=f"f{n}.ts", line=n)

        shared = dict(id="X", object="settings", field="size", component="Header", prop="value",
                      site=site(1), use=site(2), guard=site(3), changedLines=[1])
        report = dict(repo=dict(sharedMembers=[shared]), sharedChanges=[dict(after="X", sites=[site(i) for i in (4,5,6)])])
        q, = shared_members.questions(report, contract_report._item)
        self.assertNotIn("f6.ts", q["fact"])
        full = dict(questions=[q], graph=dict(contracts=report))
        parts = material.groups(full, 1, str)
        self.assertEqual(parts[0][0], "contract")
        self.assertIn("repo/f6.ts:6", show(parts))
        self.assertIn("repo/f3.ts:3", show(parts))
        pair = dict(pair="submit", field="size", to="receive.ts:9",
                    stages=[dict(stage=0, guards=[dict(at="rule.ts:2", definition="rule.ts:3")], notes=[])],
                    samples=[dict(input=0, allowed=[True,False,None])])
        pair["from"] = "sender.ts:1"
        report.update(losses=[])
        report["repo"].update(requests=[], guards=[pair], tests=dict(shapes=[]))
        full["questions"] = list(contract_report.questions(report))
        text = show(material.groups(full, 1, str))
        self.assertIn("repo/rule.ts:2", text)
        self.assertIn("repo/rule.ts:3", text)
        self.assertIn("通過 → 拒否 → 未確認", text)
        self.assertNotIn("f6.ts", text)


if __name__ == "__main__":
    unittest.main()
