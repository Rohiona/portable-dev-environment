"""Exercise the combined command on a synthetic run, including real local store validation."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli
from prreview import intake
from prreview.core import Problem, atomic, lines, load, lock


class SubmissionFixture:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pr-submit-finish-")
        self.addCleanup(tmp.cleanup)
        runs = patch.object(cli, "RUNS", Path(tmp.name), create=True)
        runs.start()
        self.addCleanup(runs.stop)
        self.run_dir = cli.RUNS / "local-test"
        self.key = self.run_dir.name
        self.done = self.run_dir / "done.json"
        self.events = self.run_dir / "review/chat/out.jsonl"
        self.events.parent.mkdir(parents=True)
        atomic(
            self.run_dir / "source.json",
            dict(
                title="件数",
                base="abc",
                head="def",
                nfiles=1,
                npackets=2,
                nchecks=1,
                excluded=0,
                warnings=[],
            ),
        )
        atomic(
            self.run_dir / "input/plan.json",
            dict(
                packets=[{"id": "P1"}, {"id": "P2"}],
                questions=[{"title": "空のとき"}],
                units=[],
                claims=[],
            ),
        )
        atomic(self.run_dir / "input/desc.md", "一覧の件数を表示する。\n")
        for side, delta in (("before", ""), ("repo", " + 1")):
            atomic(
                self.run_dir / f"input/{side}/src/items.ts",
                "export function count(x: number[]) {\n  return x.length" + delta + "\n}\n",
            )
        self.payload = dict(
            about=cli.about(),
            checked=["P1", "P2"],
            findings=[cli.finding()],
            checks=[dict(id="問い1", result="反例あり", findings=["count1"])],
            omitted=[dict(title="配色の好み", note="配色で表示内容は変わらない", refs=[])],
        )

    def submit(self, payload, result=0):
        return cli.send("submit", self.key, "--finish", stdin=payload, result=result)

    def history(self):
        return {p: p.read_bytes() for p in self.run_dir.rglob("*") if p.is_file()}


class SubmitFinish(SubmissionFixture, unittest.TestCase):
    def test_partial_then_complete_and_retry_only_final_batch(self):
        first = dict(checked=["P1"], findings=self.payload["findings"])
        message = self.submit(first, result=2)
        for word in ("about", "P2", "問い1", f"submit {self.key} --finish"):
            self.assertIn(word, message)
        self.assertNotIn("P1", message)
        self.assertFalse(self.done.exists())
        self.assertEqual(lines(self.run_dir / "work.jsonl")[0]["checked"], ["P1"])
        final = dict(self.payload, checked=["P2"])
        del final["findings"]
        self.assertIn("確定", self.submit(final))
        self.assertEqual(intake.current(self.run_dir)["finding_keys"], ["count1"])
        self.assertTrue(self.done.exists())
        self.assertFalse((self.run_dir / "review/shown.jsonl").exists())
        self.assertFalse((self.run_dir / "review/decisions.jsonl").exists())
        snapshot = self.history()
        self.assertIn("確定済み", self.submit(dict(reversed(final.items()))))
        self.submit(first, result=2)
        self.submit(dict(final, omitted=[dict(self.payload["omitted"][0], title="別の題")]), result=2)
        cli.send("submit", self.key, stdin=final, result=2)
        self.assertEqual(self.history(), snapshot)

    def test_empty_findings_require_real_coverage(self):
        bad = dict(id="問い1", result="反例なし", note="重複しない", refs=["repo/src/items.ts:99"])
        message = self.submit(dict(self.payload, findings=[], checks=[bad]), result=2)
        self.assertIn("問い1", message)
        self.assertIn("範囲が無効", message)
        self.assertNotIn("全部そろった", message)
        self.assertFalse(self.done.exists())
        good = dict(id="問い1", result="未確認", note="画面での利用方法を確認する。")
        message = self.submit(dict(checked=["P1", "P2"], checks=[good]))
        self.assertIn("確定", message)
        state = intake.current(self.run_dir)
        self.assertEqual(state["finding_keys"], [])
        self.assertEqual(state["notes"]["問い1"]["status"], "未確認")
        self.assertTrue(self.done.exists())

    def test_large_failed_batch_keeps_summary_and_retry_notice_short(self):
        plan = self.run_dir / "input/plan.json"
        atomic(plan, dict(load(plan), packets=[{"id": f"P{i}"} for i in range(1, 51)]))
        message = self.submit(dict(findings=[{}] * 40), result=2)
        self.assertIn("ほか42件", message)
        self.assertIn("ほかに37件", message)
        self.assertIn(intake.RETRY_WORK, message)
        self.assertIn(f"status {self.key}", message)
        self.assertLess(len(message), 500)
        self.assertFalse(self.done.exists())

    def test_mixed_rejection_preserves_good_items_until_correction(self):
        payload = dict(self.payload, findings=[cli.finding(), cli.finding(key="bad", size="不正")])
        message = self.submit(payload, result=2)
        for word in ("bad", "実装の量", "checked", "omitted"):
            self.assertIn(word, message)
        self.assertFalse(self.done.exists())
        first, = lines(self.run_dir / "work.jsonl")
        self.assertEqual(first["checked"], [])
        self.assertEqual(first["omitted"], payload["omitted"])
        self.assertEqual([e["key"] for e in lines(self.events) if e["t"] == "finding"], ["count1"])
        self.submit(dict(checked=["P1", "P2"]), result=2)
        self.assertFalse(self.done.exists())
        corrected = cli.finding(key="bad", title="別の画面にも影響する")
        self.assertIn("確定", self.submit(dict(findings=[corrected])))
        self.assertEqual(intake.current(self.run_dir)["finding_keys"], ["count1", "bad"])
        self.assertEqual(intake.current(self.run_dir)["omitted"], payload["omitted"])

    def test_invalid_attempt_blocks_previously_ready_run_and_allows_replace(self):
        cli.send("submit", self.key, stdin=self.payload)
        self.assertTrue(intake.current(self.run_dir)["ready"])
        bad = dict(findings=[cli.finding(brief="訂正")])
        self.assertIn("replace", self.submit(bad, result=2))
        self.assertFalse(self.done.exists())
        cli.send("finish", self.key, result=2)
        corrected = dict(findings=[cli.finding(brief="訂正", replace=True)])
        self.assertIn("確定", self.submit(corrected))
        self.assertEqual(intake.current(self.run_dir)["finding_keys"], ["count1"])
        cli.send("amend", self.key, "chat-1", "--reason", "再確認", stdin={"brief": "再訂正"})
        snapshot = self.history()
        self.submit(corrected)
        self.assertEqual(self.history(), snapshot)
        self.assertEqual(lines(self.events)[-1]["body"]["brief"], "再訂正")

    def test_board_guard_still_blocks_closure(self):
        atomic(self.events.parent / "status.json", ["中断"])
        self.assertIn("不備", self.submit(self.payload, result=2))
        self.assertFalse(self.done.exists())
        atomic(self.events.parent / "status.json", [])
        cli.send("finish", self.key)
        self.assertTrue(self.done.exists())

    def test_separate_finish_cannot_be_reopened(self):
        cli.send("submit", self.key, stdin=self.payload)
        self.assertFalse(self.done.exists())
        cli.send("finish", self.key)
        self.assertNotIn("submission", load(self.done))
        self.assertTrue(intake.verify_receipt(self.run_dir))
        snapshot = self.history()
        self.submit(self.payload, result=2)
        cli.send("finish", self.key)
        self.assertEqual(self.history(), snapshot)

    def test_concurrent_identical_calls_store_once(self):
        with ThreadPoolExecutor(max_workers=4) as workers:
            replies = list(workers.map(self.submit, [self.payload] * 4))
        self.assertEqual(sum("確定済み" in reply for reply in replies), 3)
        for name in ("attempts.jsonl", "work.jsonl"):
            self.assertEqual(len(lines(self.run_dir / name)), 1)
        self.assertEqual(sum(e["t"] == "call" for e in lines(self.events)), 1)

    def test_replay_compares_json_before_key_normalization(self):
        payload = dict(
            self.payload,
            findings=[cli.finding(key=1)],
            checks=[dict(id="問い1", result="反例あり", findings=["1"])],
        )
        with lock(self.run_dir / "review/.lock"):
            intake.submit_and_finish(self.run_dir, payload)
            snapshot = self.history()
            self.assertEqual(payload["findings"][0]["key"], 1)
            intake.submit_and_finish(self.run_dir, payload)
            payload["findings"][0]["key"] = "1"
            with self.assertRaises(Problem):
                intake.submit_and_finish(self.run_dir, payload)
            self.assertEqual(self.history(), snapshot)


if __name__ == "__main__":
    unittest.main(verbosity=2)
