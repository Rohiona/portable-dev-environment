"""End-to-end tests for mixed decisions and locally retained verification gaps."""

import json
import shutil
import unittest

import test_cli as cli
from test_cli import send


def read(path):
    return json.loads(path.read_text())


def queue(*args):
    return json.loads(send("improvements", *args, "--json"))


def block(key, item, reason="端末の準備が必要"):
    send("probe", key, item, stdin={"blocked": reason, "setup": "端末で再実行する"})


class Progress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cli.setUpModule()
        cls.addClassCleanup(cli.tearDownModule)
        cls.src = cli.RUNS / cli.start_again()

    def start(self, *findings, suffix=""):
        key = self._testMethodName + suffix
        run = cli.RUNS / key
        shutil.copytree(self.src, run)
        self.addCleanup(shutil.rmtree, run)
        plan = read(run / "input/plan.json")
        checks = [dict(id=f"問い{i+1}", result="未確認", note="追加で調査する")
                  for i, _ in enumerate(plan["questions"])]
        send("submit", key, "--finish", stdin=dict(
            findings=list(findings), about=cli.about(), checks=checks,
            checked=[p["id"] for p in plan["packets"]]))
        return key

    def test_finish_and_draft_then_recheck(self):
        key = self.start(cli.finding(), cli.finding(key="other", title="設定が消える",
                         weight="小", harm="データが消える・おかしくなる"))
        cli.confirm(key)
        send("next", key, result=2)  # an attempt is still required
        block(key, "chat-2")
        first = send("next", key)
        self.assertLess(first.index("重大な影響の可能性"), first.index("【V1・chat-1】"))
        self.assertIn("設定が消える", first)
        self.assertEqual(first, send("resume", key))
        send("answer", key, "V1", "fix", "試験用の回答")
        end = send("next", key)
        self.assertIn("確認済み分の一問一答完了・未確認事項あり", end)
        self.assertIn("未回答 0件、保留 0件、判断済み 1件", end)
        self.assertEqual(set(json.loads(send("selected", key))), {"chat-1"})
        send("draft", key, "chat-2", stdin="許可されない", result=2)
        send("draft", key, "chat-1", stdin="一覧の件数を確認してください")
        drafts = send("drafts", key)
        self.assertIn("一覧の件数を確認してください", drafts)
        self.assertNotIn("設定が消える", drafts)
        task, = queue(key)["issues"]
        self.assertEqual(task["item"], "chat-2")
        self.assertEqual(task["setup"], "端末で再実行する")
        self.assertIn("repo/src/items.ts:2", task["refs"])
        self.assertNotIn("probe", json.dumps(task, ensure_ascii=False))
        cli.confirm(key, "chat-2")
        self.assertEqual(queue(key)["count"], 0)
        reopened = send("resume", key)
        self.assertIn("【V2・chat-2】", reopened)
        self.assertNotIn("未確認の改善課題", reopened)
        self.assertEqual(drafts, send("drafts", key))
        self.assertEqual(len(json.loads(send("evidence", key, "chat-2"))), 2)

    def test_each_view_uses_current_not_cached_issues(self):
        key = self.start(cli.finding(), cli.finding(key="other", title="切替の結果", harm="分からない"))
        cli.confirm(key)
        block(key, "chat-2", "最初の理由")
        self.assertIn("重大性不明 1件", send("next", key))
        block(key, "chat-2", "新しい理由")
        self.assertEqual(queue(key)["count"], 1)
        card = send("resume", key)
        self.assertIn("新しい理由", card)
        self.assertNotIn("最初の理由", card)
        self.assertIn("【V1・chat-1】", card)
        cli.confirm(key, "chat-2")
        self.assertNotIn("未確認の改善課題", send("resume", key))
        send("answer", key, "V1", "skip", "回答の確認")
        self.assertIn("【V2・chat-2】", send("next", key))

    def test_index_is_scoped_and_rebuilt_from_history(self):
        a = self.start(cli.finding())
        b = self.start(cli.finding(harm="権限・情報漏れ"), suffix="_second")
        for key in (a, b):
            block(key, "chat-1")
        original = cli.RUNS / a / "verification.jsonl"
        record = read(original)
        self.assertEqual(record.pop("improvement")["title"], cli.finding()["title"])
        # Existing runs have no embedded task. Querying them must be read-only.
        original.write_text(json.dumps(record)+"\n")
        snapshot = original.read_bytes()
        project = read(cli.RUNS / b / "source.json")["project"]
        for _ in range(2):
            result = queue("--repo", project)
            self.assertEqual(result["by_stage"], {"実行未完了": 2})
            self.assertEqual([x["run"] for x in result["issues"]], [b, a])
        self.assertEqual(snapshot, original.read_bytes())
        self.assertEqual(queue("--repo", "other-project")["count"], 0)
        self.assertIn("次の準備", send("improvements", a))
        send("improvements", result=2)
        send("improvements", a, "--repo", project, result=2)
        self.assertIn("一問一答の対象は0件", send("next", a))
        self.assertFalse((cli.RUNS / a / "review/shown.jsonl").exists())
        self.assertEqual(json.loads(send("selected", a)), {})
        send("defer", b, "chat-1", "--reason", "実機確認は後日")
        self.assertEqual(queue(b)["issues"][0]["stage"], "本人が保留")
        send("amend", a, "chat-1", "--reason", "訂正", stdin=dict(when="別の条件"))
        self.assertEqual(queue(a)["count"], 0)
        self.assertIn("先に全候補", send("next", a, result=2))

    def test_unknown_state_does_not_become_eligible(self):
        key = self.start(cli.finding())
        block(key, "chat-1")
        path = cli.RUNS / key / "verification.jsonl"
        record = read(path)
        record["state"] = "新しい状態"
        path.write_text(json.dumps(record)+"\n")
        for cmd in ("next", "status", "selected", "improvements"):
            self.assertIn("不明な検証状態", send(cmd, key, result=2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
