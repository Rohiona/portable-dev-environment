"""Synthetic CLI boundaries and a controllable clock, without live review data."""

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import budget, cli, core


class Budget(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(TemporaryDirectory()))
        self.run_dir = directory / "review-1"
        (self.run_dir / "review").mkdir(parents=True)
        core.atomic(self.run_dir / "source.json", dict(verification=1, base="a", head="b"))
        self.state = self.run_dir / "budget.json"
        self.now = 0
        stack.enter_context(patch.object(core, "RUNS", directory))
        stack.enter_context(patch.object(budget, "_now", side_effect=lambda: self.now))
        self.errors = stack.enter_context(redirect_stderr(StringIO()))
        self.parser = cli.parser()

    def command(self, name, *args):
        return cli.dispatch(self.parser.parse_args([name, self.run_dir.name, *args]))

    def control(self, *args):
        return self.command("budget", *args)

    def test_preparation_counts_and_waiting_cannot_be_bypassed(self):
        self.assertIn("キャッシュ除外） 不明", self.control("start"))
        self.now = 179_999
        self.assertNotIn("ここで報告", self.control("start"))
        self.now = 180_000
        self.assertIn("ここで報告", self.control())
        with self.assertRaises(core.Problem):
            self.control("continue", "続けて")
        self.now = 600_000
        with patch.object(cli, "_dispatch") as command:
            for args in (
                ("probe", "case-1", "--replay"), ("compare-dry", "D1"),
                ("next",), ("choose", "chat-1", "fix", "依頼"), ("budget", "start"), ("budget", "end"),
            ):
                with self.assertRaisesRegex(core.Problem, "続行するか本人に確認"):
                    self.command(*args)
            command.assert_not_called()
        self.now += 3_600_000
        self.assertIn("累計10分0秒、本人の回答待ち", self.control())
        for args in (("continue",), ("continue", " "), ("resume", "再開して")):
            with self.assertRaises(core.Problem):
                self.control(*args)
        self.assertEqual(core.load(self.state)["responses"], [])
        self.assertFalse((self.run_dir / "review/decisions.jsonl").exists())
        self.assertIn("累計20分0秒時点", self.control("continue", "続けて"))
        self.now += 599_999
        self.assertIn("計測中", self.control())
        self.now += 1
        self.assertIn("本人の回答待ち", self.control())

    def test_pause_and_resume_only_extend_after_a_due_check(self):
        self.control("start")
        self.now += 100_000
        self.control("pause", "いったん中断")
        self.now += 3_600_000
        self.assertIn("累計1分40秒、中断中", self.control())
        for args in (("resume",), ("start",), ("continue", "続けて")):
            with self.assertRaises(core.Problem):
                self.control(*args)
        self.control("resume", "再開して")
        self.now += 500_000
        self.assertIn("本人の回答待ち", self.control())
        self.control("pause", "今日はここまで")
        self.now += 3_600_000
        self.assertIn("累計20分0秒時点", self.control("resume", "再開して"))
        replies = core.load(self.state)["responses"]
        self.assertEqual([r["action"] for r in replies], ["pause", "resume"] * 2)
        self.assertEqual(replies[2]["words"], "今日はここまで")

    def test_crossing_during_preview_preserves_json_and_rejects_the_next_call(self):
        def preview(args):
            self.now += 617_000
            return '{"ok": true}'

        args = Namespace(command="ui-preview", run=self.run_dir.name)
        with patch.object(cli, "_dispatch", side_effect=preview) as call:
            self.assertTrue(json.loads(cli.dispatch(args))["ok"])
            self.assertIn("続行するか本人に確認", self.errors.getvalue())
            with self.assertRaises(core.Problem):
                cli.dispatch(args)
            call.assert_called_once()
        with patch.object(cli, "_dispatch", return_value="[]"):
            self.assertEqual(json.loads(self.command("evidence", "case-1")), [])
        self.assertIn("累計20分17秒時点", self.control("continue", "続けて"))

    def test_preparation_warning_precedes_the_next_tool(self):
        self.control("start")
        self.now = 180_000

        def verify(args):
            self.assertIn("ここで報告", self.errors.getvalue())
            return "結果"

        with patch.object(cli, "_dispatch", side_effect=verify):
            self.assertEqual("結果", self.command("probe", "case-1"))
            self.assertEqual("結果", self.command("read", "repo/src/test.ts:1"))
        self.assertEqual(self.errors.getvalue().count("ここで報告"), 1)

    def test_automatic_start_failures_dialogue_and_end(self):
        def fail(args):
            self.now += 150_000
            raise core.Problem("検証失敗")

        with patch.object(cli, "_dispatch", side_effect=fail):
            with self.assertRaisesRegex(core.Problem, "検証失敗"):
                self.command("compare-dry", "D1")
        self.now += 30_000
        with patch.object(cli, "_dispatch", return_value="質問"):
            self.command("next")
            self.now += 3_600_000
            self.assertIn("累計3分0秒、計測外", self.control())
            self.command("probe", "case-2")
            self.now += 60_000
            self.control("end")
            self.now += 3_600_000
            self.assertIn("累計4分0秒、計測外", self.control())
        self.control("start")
        self.now += 360_000
        self.assertIn("本人の回答待ち", self.control())

    def test_interrupted_tool_does_not_charge_idle_time(self):
        self.control("start")
        self.now = 59_000
        with patch.object(cli, "_dispatch", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.command("probe", "case-1")
        self.now += 3_600_000
        self.assertIn("累計0分59秒、中断中", self.control())
        saved = self.state.read_bytes()
        with patch.object(cli, "_dispatch", return_value="一覧"):
            for name in ("resume", "list"):
                self.assertEqual(self.command(name), "一覧")
        self.assertEqual(saved, self.state.read_bytes())
        self.assertIn("累計0分59秒、計測中", self.control("resume", "再開して"))

    def test_stop_preserves_probe_history_and_other_reviews(self):
        core.atomic(self.run_dir / "done.json", {})
        item = dict(kind="指摘", sha="x", body=dict(title="表示の確認", refs=[]))
        board = dict(X={"case-1": item}, answered=[])
        spec = dict(blocked="画面を開けない", setup="手順を確認する")
        with patch.object(cli, "validated_board", return_value=board), patch.object(
            cli.intake, "read_json", return_value=spec
        ), patch.object(cli.evidence, "artifact", return_value={}):
            self.command("probe", "case-1")
            original = self.command("evidence", "case-1")
            self.assertEqual(json.loads(original)[0]["plan"], spec)
            self.now = 600_000
            with self.assertRaisesRegex(core.Problem, "続行するか本人に確認"):
                self.command("probe", "case-1")
            self.assertEqual(original, self.command("evidence", "case-1"))
            self.assertIn("表示の確認", self.command("evidence"))
        other = self.run_dir.with_name("review-2")
        (other / "review").mkdir(parents=True)
        core.atomic(other / "source.json", {})
        args = self.parser.parse_args(["budget", other.name, "start"])
        self.assertIn("累計0分0秒、計測中", cli.dispatch(args))
        self.assertIn("本人の回答待ち", self.control())

    def test_token_threshold_is_cumulative(self):
        self.assertNotIn("ここで報告", self.control("--tokens", "29999"))
        self.assertIn("ここで報告", self.control("--tokens", "30000"))
        with self.assertRaises(core.Problem):
            self.control("--tokens", "0")
        self.assertIn("30000トークン", self.control())

    def test_old_probe_durations_seed_the_clock_once(self):
        path = self.run_dir / "verification.jsonl"
        for item in ("case-1", "case-2"):
            core.log(path, dict(event="probe", item=item, ms=20_000, revision=True))
        original = path.read_bytes()
        self.assertIn("ここで報告", budget.summary(self.run_dir))
        self.assertFalse(self.state.exists())
        self.assertIn("台本修正 2回", self.control("start"))
        self.now += 20_000
        self.assertEqual(original, path.read_bytes())
        core.log(path, dict(event="probe", item="case-1", ms=10_000, revision=False))
        result = self.control()
        self.assertIn("累計1分0秒", result)
        self.assertIn("実行検証のみ 50.0秒", result)
        self.assertIn("以前の準備・調査時間は不明", result)

    def test_concurrent_permission_is_consumed_once(self):
        self.control("start")
        self.now = 600_000
        self.control()

        def reply(_):
            try:
                self.control("continue", "続けて")
                return True
            except core.Problem:
                return False

        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(sum(pool.map(reply, range(3))), 1)
        self.assertEqual(len(core.load(self.state)["responses"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
