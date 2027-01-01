"""Full result inventory, including the cases where a decision is not possible."""

import hashlib
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from test_submit_finish import SubmissionFixture, cli
from prreview import intake, results, __version__
from prreview.core import atomic, digest, load, Problem


class Results(SubmissionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        path = self.run_dir / "source.json"
        tree = path.parent / "input/tree-id.json"
        manifest = {}
        for side in ("before", "repo"):
            body = (tree.parent / side / "src/items.ts").read_bytes()
            oid = hashlib.sha1(b"blob " + str(len(body)).encode() + b"\0" + body).hexdigest()
            manifest[side] = {"src/items.ts": oid}
        atomic(tree, manifest)
        atomic(path, dict(load(path), tool_version=__version__, verification=1,
                          artifacts={tree.name: digest(tree.read_bytes())},
                          description_sha256=digest((tree.parent / "desc.md").read_bytes())))

    def report(self):
        return json.loads(cli.send("list", self.key, "--json"))

    def block(self, item, number):
        cli.send("probe", self.key, item, stdin=dict(
            blocked=f"理由{number}は端末の制約", setup=f"準備{number}を行う"))

    def test_inventory_has_every_candidate_and_no_implicit_answer(self):
        items = [cli.finding(key=f"id{i}", title=f"表示先{i}の件数") for i in range(6)]
        items.append(dict(items[0], key="alias"))
        check = dict(id="問い1", result="反例あり", findings=["alias", "id2"])
        self.submit(dict(self.payload, findings=items, checks=[check]))
        for n in range(1, 7):
            self.block(f"chat-{n}", n)
        original = self.history()
        report = self.report()
        text = cli.send("list", self.key)
        self.assertEqual(text, cli.send("resume", self.key))
        self.assertEqual(report, json.loads(cli.send("resume", self.key, "--json")))
        self.assertEqual(self.history(), original)
        self.assertFalse((self.run_dir / "review/shown.jsonl").exists())
        self.assertTrue(report["complete"])
        self.assertTrue(report["sealed"])
        self.assertEqual(report["missing"], [])
        self.assertEqual(report["counts"]["candidates"], 6)
        self.assertEqual(report["counts"]["unconfirmed"], 6)
        self.assertEqual(report["counts"]["confirmed"], 0)
        self.assertEqual(report["counts"]["excluded"], 1)
        self.assertEqual(report["counts"]["aliases"], 1)
        self.assertEqual(report["questions"][0]["findings"], ["chat-1", "chat-3"])
        self.assertEqual(report["aliases"][0]["target"], "chat-1")
        self.assertIn("alias → chat-1", text)
        self.assertIn("配色で表示内容は変わらない", text)
        for i in range(1, 7):
            for label in (f"【chat-{i}】", f"理由{i}は端末の制約", f"準備{i}を行う"):
                self.assertEqual(text.count(label), 1)
        for item in ("chat-1", "T1", "問い1", "alias"):
            cli.send("choose", self.key, item, "fix", "修正希望", result=2)
        self.assertEqual(json.loads(cli.send("selected", self.key)), {})

    def test_full_text_and_json_include_pending_but_cannot_pass(self):
        self.submit(self.payload)
        for cmd, flag in (("list", ["--json"]), ("resume", [])):
            response = subprocess.run(
                [cli.ROOT / "pr-review", cmd, self.key, *flag],
                env=dict(os.environ, PR_REVIEW_RUNS=str(cli.RUNS)),
                capture_output=True, text=True, timeout=30)
            self.assertEqual(response.returncode, 2)
            self.assertIn("chat-1", response.stderr)
            for part in ("chat-1", "T1", "問い1", "検証前"):
                self.assertIn(part, response.stdout)
            if flag:
                report = json.loads(response.stdout)
                self.assertFalse(report["complete"])
                self.assertEqual(report["missing"], ["chat-1"])
        self.block("chat-1", 1)
        self.assertTrue(self.report()["complete"])

    def test_user_choice_does_not_remove_items_or_select_peers(self):
        first = dict(self.payload["findings"][0], size="コードは変えない", touch=["desc.md:1"])
        other = dict(first, key="other", title="別の表示先")
        self.submit(dict(self.payload, findings=[first, other]))
        for item in ("chat-1", "chat-2"):
            cli.send("probe", self.key, item, stdin=dict(fact="説明が不足", basis="desc.md:1"))
        self.assertEqual(self.report()["counts"]["confirmed"], 2)
        cli.send("choose", self.key, "chat-2", "fix", "二つ目だけ")
        cli.send("choose", self.key, "chat-2", "ask", "再指定", result=2)
        self.assertEqual(set(json.loads(cli.send("selected", self.key))), {"chat-2"})
        self.assertEqual(json.loads(cli.send("stats", self.key))["個別IDで指定"], 1)
        cli.send("draft", self.key, "chat-2", stdin="修正をお願いします")
        cli.send("draft", self.key, "chat-1", stdin="対象外", result=2)
        self.assertIn("修正をお願いします", cli.send("drafts", self.key))
        rows = self.report()["findings"]
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0]["decision"])
        self.assertEqual(rows[1]["decision"]["words"], "二つ目だけ")
        cli.send("change", self.key, "chat-2", "skip", "取り下げ")
        self.assertNotIn("修正をお願いします", cli.send("drafts", self.key))
        self.assertIn("取り下げ", cli.send("list", self.key))
        cli.send("void", self.key, "chat-2", "再検討")
        self.assertIsNone(self.report()["findings"][1]["decision"])

    def test_returned_note_preserves_route_through_multiple_edits(self):
        self.submit(self.payload)
        self.block("chat-1", 1)
        candidate = cli.finding(title="別の指摘")
        del candidate["key"]
        cli.send("amend", self.key, "T1", "--reason", "条件を確認", stdin=candidate)
        self.block("chat-2", 2)
        cli.send("amend", self.key, "chat-2", "--reason", "条件を訂正", stdin=dict(when="他の画面"))
        self.block("chat-2", 3)
        r = self.report()
        self.assertEqual(r["counts"]["candidates"], 2)
        self.assertEqual(r["counts"]["excluded"], 0)
        self.assertEqual(r["omitted"][0]["restored_to"], "chat-2")
        text = cli.send("list", self.key)
        self.assertIn("条件を確認", text)
        self.assertIn("理由3", text)
        self.assertNotIn("理由2", text)

    def test_legacy_omissions_have_no_invented_reason(self):
        self.submit(self.payload)
        self.block("chat-1", 1)
        done = load(self.done)
        del done["receipt"]
        atomic(self.done, done)
        path = self.run_dir / "source.json"
        atomic(path, dict(load(path), tool_version="1.14.0"))
        work = self.run_dir / "work.jsonl"
        atomic(work, json.dumps(dict(load(work), omitted=["題だけ"])))
        report = self.report()
        self.assertFalse(report["sealed"])
        self.assertIn("理由の記録なし", report["omitted"][0]["reason"])
        self.assertIn("題だけ", cli.send("list", self.key))

    def test_lost_retry_cannot_silently_restore_an_earlier_result(self):
        self.submit(self.payload)
        self.block("chat-1", 1)
        path = self.run_dir / "verification.jsonl"
        old = path.read_bytes()
        self.block("chat-1", 2)
        self.assertIn("理由2", cli.send("list", self.key))
        path.write_bytes(old)
        self.assertIn("欠落", cli.send("list", self.key, result=2))
        cli.send("probe", self.key, "chat-1", stdin=dict(blocked="端末", setup="再準備"), result=2)

    def test_incomplete_source_and_incomplete_render_fail_closed(self):
        self.submit(self.payload)
        self.block("chat-1", 1)
        rows = self.report()
        with patch.object(results, "finding_text", return_value=""):
            with self.assertRaises(Problem):
                results.render(rows)
        with self.assertRaises(Problem):
            results.reconcile("同数の取り違え", ["a", "b"], ["a", "a"])
        with self.assertRaises(Problem):
            results.reconcile("重複", ["a"], ["a", "a"])
        self.events.write_text("")
        for cmd in ("list", "resume", "selected"):
            self.assertIn("一致しません", cli.send(cmd, self.key, result=2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
