"""A failing test can explain a chosen fix. It must never choose the fix."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import dialogue, evidence, results
from prreview.core import Problem, lines


class RegressionDrafts(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run = Path(folder.name)
        (self.run / "done.json").write_text("{}")
        self.event = dict(id="chat-1", sha="first", key="case", body=dict(
            kind="指摘", title="空の一覧の件数", brief="空の一覧が1件と表示されます。",
            tests="足さなくてよい", size="数行", fix="項目の数を返す。",
        ))
        self.test = {
            "red": True, "added": True, "test": "src/items.test.ts",
            "name": "count([]) は 0 を返す", "expected": "0", "received": "1",
        }
        self.proof = dict(id="observation", event="probe", state=evidence.CONDITIONAL,
                          tool_version="example", proof=dict(jest=self.test),
                          plan=dict(condition="一覧が空のとき", basis="desc.md:1"),
                          reason="Jest RED")
        self.choice = dict(action=dialogue.ACTIONS["fix"], a="A1", words="修正を依頼", 指摘=["chat-1"])
        self.board = {"answered": [self.choice], "X": {"chat-1": self.event},
                      "verified": {"chat-1": dialogue.receipt(self.proof)}}
        for name, value in (("validated_board", self.board), ("proofs", {"chat-1": self.proof})):
            mock = patch.object(dialogue, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_list_shows_red_before_a_decision_and_does_not_create_a_draft(self):
        self.board["answered"].clear()
        finding = results._finding(self.event, self.proof, None, None, None)
        self.assertEqual(finding["regression"], self.test)
        shown = results.finding_text(finding)
        self.assertIn("RED", shown)
        self.assertNotIn("追加不要", shown)
        self.assertNotIn("いただけますか", shown)
        self.assertEqual(dialogue.selected(self.run), {})
        with self.assertRaises(Problem):
            dialogue.put_draft(self.run, "chat-1", "確認")
        self.assertFalse((self.run / "drafts.jsonl").exists())

    def test_only_explicit_fix_includes_verified_case_and_idempotent_addition_request(self):
        suggestion = dialogue.selected(self.run)["chat-1"]["suggested_draft"]
        self.assertFalse((self.run / "drafts.jsonl").exists())
        for term in ("一覧が空のとき", "PR の説明", "期待値", "0", "1", "修正", "回帰テスト", "追加", self.test["name"]):
            self.assertIn(term, suggestion)
        for text in (suggestion, "一覧の件数が多く表示されます。"):
            dialogue.put_draft(self.run, "chat-1", text)
            body = lines(self.run / "drafts.jsonl")[-1]["body"]
            self.assertTrue(body.startswith(text))
            self.assertEqual(body.count("回帰テスト"), 1)
            self.assertEqual(body.count("期待値"), 1)
            dialogue.put_draft(self.run, "chat-1", body)
            self.assertEqual(lines(self.run / "drafts.jsonl")[-1]["body"], body)
        with self.assertRaises(Problem):
            dialogue.put_draft(self.run, "chat-1", "x" * 2999)
        with self.assertRaises(Problem):
            dialogue.put_draft(self.run, "chat-1", " ")

    def test_already_covered_case_does_not_ask_for_another_test(self):
        self.test["added"] = False
        self.proof["plan"]["basis"] = "repo/docs/rules.md:7"
        dialogue.put_draft(self.run, "chat-1", "指摘です。")
        body = lines(self.run / "drafts.jsonl")[-1]["body"]
        for term in ("既存", "src/items.test.ts", "docs/rules.md:7", "修正"):
            self.assertIn(term, body)
        self.assertNotIn("追加", body)

    def test_other_actions_and_other_evidence_keep_their_text(self):
        for action in ("ask", "tip", "fix"):
            self.choice["action"] = dialogue.ACTIONS[action]
            if action == "fix":
                self.proof["proof"].clear()
            self.assertNotIn("suggested_draft", dialogue.selected(self.run)["chat-1"])
            dialogue.put_draft(self.run, "chat-1", "本文")
            self.assertEqual(lines(self.run / "drafts.jsonl")[-1]["body"], "本文")

    def test_only_missing_lines_are_appended_and_markdown_is_literal(self):
        self.test.update(expected="`zero`", received="one\ntwo")
        text = dialogue.selected(self.run)["chat-1"]["suggested_draft"]
        self.assertIn("`` `zero` ``", text)
        self.assertIn(r"one\ntwo", text)
        last = text.splitlines()[-1]
        dialogue.put_draft(self.run, "chat-1", last)
        saved = lines(self.run / "drafts.jsonl")[-1]["body"]
        self.assertEqual(saved.count(last), 1)
        self.assertIn("期待値", saved)

    def test_unknown_and_stale_evidence_do_not_authorize_repair(self):
        self.proof["id"] = "new"
        with self.assertRaises(Problem):
            dialogue.put_draft(self.run, "chat-1", "古い判断")
        self.proof["state"] = evidence.UNKNOWN
        self.board["verified"]["chat-1"] = dialogue.receipt(self.proof)
        row = results._finding(self.event, self.proof, dict(
            stage="未確認", priority="要確認", setup="仕様の確認"), None, None)
        self.assertNotIn("regression", row)
        self.assertIn("Jest RED（未確認）", results.finding_text(row))
        with self.assertRaises(Problem):
            dialogue.put_draft(self.run, "chat-1", "未確認")


if __name__ == "__main__":
    main()
