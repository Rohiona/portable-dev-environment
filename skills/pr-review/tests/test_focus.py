"""The union of the common view and all parts must cover the full review."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli
from prreview import focus, prepare, related
from prreview.core import Problem, atomic, lines


class Focus(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="review-focus-")
        self.addCleanup(tmp.cleanup)
        runs = patch.object(cli, "RUNS", Path(tmp.name) / "runs", create=True)
        runs.start()
        self.addCleanup(runs.stop)
        self.key = "local-parts"
        self.run_dir = cli.RUNS / self.key
        self.root = self.run_dir / "input"
        self.events = self.run_dir / "review/chat/out.jsonl"
        for side in ("before", "repo"):
            atomic(
                self.root / side / "src/items.ts",
                "export function count(items: any[]) {\n  return items.length\n}\n",
            )
            atomic(
                self.root / side / "src/b.ts",
                "import { count } from './items'\nexport const n = count([])\n",
            )
        atomic(
            self.root / "repo/src/items.ts",
            "export function count(items: any[]) {\n  return items.length + 1\n}\n",
        )
        atomic(self.root / "desc.md", "一覧の件数を表示する。\n")
        atomic(
            self.root / "packets/P1.txt",
            "===== src/items.ts\n@@ -2 +2 @@\n-    2   return items.length\n+    2   return items.length + 1\n",
        )
        atomic(
            self.root / "packets/P2.txt",
            "===== src/b.ts\n@@ -1 +1,2 @@\n     1 import { count } from './items'\n+    2 export const n = count([])\n",
        )
        self.plan = dict(
            packets=[dict(id="P1", files=["src/items.ts"]), dict(id="P2", files=["src/b.ts"])],
            units=[dict(name="count", file="src/items.ts", kind="関数", **{"from": 1, "to": 3})],
            notes=["参照 src/b.ts:2", "共通 src/b.ts:2 と src/items.ts:2"],
            claims=[dict(n=1, src="説明文", text="一覧の件数を表示する。")],
            questions=[
                dict(kind="表示", title="空なら", fact="repo/src/items.ts:2", ask="表示は同じか"),
                dict(kind="表示", title="呼び出し", fact="src/b.ts:2", ask="空ならどうか"),
                dict(
                    kind="契約",
                    title="両側",
                    fact="範囲を確認",
                    ask="同じか",
                    sites=[{"ref": "repo/src/b.ts:2"}],
                    peers=["repo/src/items.ts:2"],
                ),
                dict(kind="契約", title="共通", fact="位置未定", ask="説明に合うか"),
            ],
            warnings=[],
            files=[{}, {}],
            related=[],
        )
        self.plan["related"] = related.build(
            self.root,
            self.plan,
            [
                dict(
                    file="src/b.ts",
                    line=2,
                    kind="definition",
                    path="src/items.ts",
                    start=1,
                    end=3,
                    anchor=1,
                )
            ],
        )
        atomic(self.root / "plan.json", self.plan)
        prepare.materialize(
            self.run_dir,
            dict(title="テストのPR", project="example", base="1" * 40, head="2" * 40, excluded=0),
            self.plan,
        )

    def part(self, n, content=None, rc=0):
        return cli.send(
            "submit", self.key, "--part", f"P{n}", stdin=content or self.payload(n), result=rc
        )

    def payload(self, n):
        return dict(
            checked=[f"P{n}"],
            findings=[cli.finding()],
            checks=[dict(id=f"問い{n}", result="反例あり", findings=["count1"])],
        )

    def finish(self, result=0):
        return cli.send(
            "submit",
            self.key,
            "--finish",
            result=result,
            stdin=dict(
                about=cli.about(),
                checks=[
                    dict(id=f"問い{n}", result="未確認", note="追加資料が必要") for n in [3, 4]
                ],
            ),
        )

    def test_coverage(self):
        a = focus.routing(self.plan)
        self.assertEqual(a[None]["checks"], [2, 3])
        self.assertEqual(a["P2"]["checks"], [1])
        self.assertEqual(a["P1"]["checks"], [0])
        self.assertEqual(a[None]["notes"], [1])
        self.assertEqual(a["P1"]["links"], {"P2"})
        self.assertEqual(a["P2"]["links"], {"P1"})
        for name in ("units", "notes", "checks"):
            self.assertEqual(
                sorted(i for x in a.values() for i in x[name]),
                list(range(len(self.plan["questions" if name == "checks" else name]))),
            )
        common = cli.send("focus", self.key)
        self.assertIn("===== format", common)
        self.assertNotIn("===== P1", common)
        first = cli.send("focus", self.key, "P1")
        self.assertIn("===== P1", first)
        self.assertNotIn("===== P2", first)
        self.assertIn("問い1　空なら", first)
        self.assertNotIn("問い2　呼び出し", first)
        self.assertIn("未確認の差分　P1、P2", cli.send("status", self.key))
        for cmd in ("focus", "related"):
            cli.send(cmd, self.key, "../P1", result=2)
            cli.send(cmd, self.key, "P3", result=2)
            cli.send(cmd, self.key, "--page", 0, result=2)
        self.assertFalse(self.events.exists())

    def test_same_finding_two_packets_two_checks_one_decision(self):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(self.part, [1, 2]))
        self.assertIn("未提出", cli.send("status", self.key))
        before = self.events.read_bytes()
        self.part(1)
        self.part(2)
        self.assertEqual(before, self.events.read_bytes())
        self.assertEqual(len(lines(self.run_dir / "work.jsonl")), 2)
        self.assertIn("未回答 1件", self.finish())
        rows = lines(self.events)
        self.assertEqual(len([r for r in rows if r["t"] == "finding"]), 1)
        self.assertEqual(len([r for r in rows if r["t"] == "check"]), 4)
        self.assertEqual(json.loads(cli.send("selected", self.key)), {})
        self.assertIn("chat-1", cli.send("next", self.key))
        cli.send("answer", self.key, "V1", "tip", "表示の件だけ")
        self.assertEqual(list(json.loads(cli.send("selected", self.key))), ["chat-1"])

    def test_different_findings_with_same_key_and_retry(self):
        second = self.payload(2)
        second["findings"][0]["title"] = "別の影響"
        self.part(1)
        self.part(2, second)
        self.part(2, dict(reversed(list(second.items()))))
        rows = lines(self.events)
        self.assertEqual(
            {r["key"] for r in rows if r["t"] == "finding"}, {"P1-count1", "P2-count1"}
        )
        self.assertEqual(len(lines(self.run_dir / "work.jsonl")), 2)
        self.assertIn("未回答 2件", self.finish())

    def test_missing_review_and_invalid_claims(self):
        for update in (
            {"about": cli.about()},
            {"checked": ["P2"]},
            {"checked": ["P1", "P2"]},
            {"checked": []},
            {"checks": []},
            {"checks": self.payload(2)["checks"]},
            {"findings": [cli.finding(replace=True)]},
        ):
            self.part(1, {**self.payload(1), **update}, rc=2)
        self.part(9, rc=2)
        cli.send("submit", self.key, "--part", "P1", "--finish", stdin=self.payload(1), result=2)
        self.assertFalse(self.events.exists())
        self.part(1)
        self.assertIn("P2", self.finish(result=2))
        self.part(2, {**self.payload(2), "findings": [cli.finding(brief="")]}, rc=2)
        self.assertIn("P2", cli.send("status", self.key))
        self.assertFalse((self.run_dir / "done.json").exists())
        cli.send("next", self.key, result=2)

    def test_do_not_assign_by_suffix_or_let_a_worker_claim_another_check(self):
        self.plan["packets"].append(dict(id="P3", files=["b.ts"]))
        self.plan["questions"].append(dict(fact="未変更 repo/other/b.ts:2"))
        slots = focus.routing(self.plan)
        self.assertEqual(slots["P2"]["checks"], [1])
        self.assertEqual(slots["P3"]["checks"], [])
        self.assertEqual(slots[None]["checks"], [2, 3, 4])
        text = self.part(1)
        self.assertIn("P1", text)
        self.assertNotIn("P2", text)
        self.assertNotIn("問い2", text)
        self.assertNotIn("未提出", text)

    def test_previous_body_after_a_correction_is_not_mistaken_for_a_retry(self):
        self.part(1)
        corrected = cli.finding(key="P1-count1", title="再調査した件数", replace=True)
        cli.send("submit", self.key, stdin=dict(findings=[corrected]))
        self.part(2)
        self.assertIn("未回答 2件", self.finish())
        self.assertEqual(len([r for r in lines(self.events) if r["t"] == "alias"]), 0)

    def test_receipt_is_immutable(self):
        self.part(1)
        before = self.events.read_bytes()
        changed = self.payload(1)
        changed["checks"] = [dict(id="問い1", result="未確認", note="違う回答")]
        self.part(1, changed, rc=2)
        self.assertEqual(before, self.events.read_bytes())

    def test_no_change_to_legacy_runs(self):
        plan = dict(self.plan)
        del plan["related"]
        atomic(self.root / "plan.json", plan)
        self.assertIn("索引はありません", cli.send("related", self.key, "--index"))
        self.assertIn("===== P2", cli.send("focus", self.key, "P2"))
        self.assertIn("+    2 ", cli.send("brief", self.key))

    def test_only_unseen_source_lines(self):
        self.assertIn("src/items.ts:1-3", cli.send("related", self.key, "P2", "--index"))
        full = cli.send("related", self.key)
        self.assertIn("1 export function", full)
        self.assertIn("3 }", full)
        self.assertNotIn("items.length", full)
        self.assertIn("items.length", cli.send("related", self.key, "P2"))
        self.assertIn("ありません", cli.send("related", self.key, "P1"))
        self.assertEqual(
            related.packet_lines(
                self.plan["packets"][0], (self.root / "packets/P1.txt").read_text()
            ),
            {"src/items.ts": {2}},
        )

    def test_excerpts_do_not_chase_links(self):
        other = self.run_dir / "outside.ts"
        other.write_text("DO_NOT_RETURN\n" * 3)
        name = self.root / "repo/src/items.ts"
        name.unlink()
        name.symlink_to(other)
        result = cli.send("related", self.key)
        self.assertIn("検証できません", result)
        self.assertNotIn("DO_NOT_RETURN", result)
        name.unlink()
        os.link(other, name)
        self.assertNotIn("DO_NOT_RETURN", cli.send("related", self.key))
        for path in ("../outside.ts", "a/../outside.ts", "not.ts:12", "doc.md"):
            self.plan["related"][0]["path"] = path
            with self.assertRaises(Problem):
                related.detail(self.run_dir, self.plan)


if __name__ == "__main__":
    unittest.main(verbosity=2)
