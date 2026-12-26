"""Offline contract from changed state to review, with no automatic decisions."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli
from prreview import focus, prepare
from prreview.core import load


class StateFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="review-state-")
        self.addCleanup(tmp.cleanup)
        cli.REPO = Path(tmp.name) / "source"
        cli.RUNS = Path(tmp.name) / "runs"
        cli.REPO.mkdir()
        cli.git("init", "-q")
        cli.git("config", "user.name", "Fixture")
        cli.git("config", "user.email", "fixture@example.invalid")
        self.src = cli.REPO / "src"
        self.src.mkdir()

    def commit(self, files):
        for path, text in files.items():
            (self.src / path).write_text(text)
        cli.git("add", "--", "src")
        cli.git("commit", "-qm", "fixture")

    def test_shared_boolean_across_packets(self):
        library = """let started = false
export function select() { started = true }
export function pending() { return started }
window.addEventListener("hashchange", () => { started = false })
"""
        reader = """import { pending as wasStarted } from './flags'
export function confirm(){ if (wasStarted()) submit() }
"""
        self.commit({"flags.ts": "export const old = 1\n"})
        # Force two distinct packets. Only the coordinator can own a cross-file check.
        self.commit({"flags.ts": library, "padding.txt": "unchanged-type\n" * 650, "view.ts": reader})
        key = cli.start_again()
        root = cli.RUNS / key
        plan = load(root / "input/plan.json")
        self.assertEqual(plan["warnings"], [])
        self.assertGreater(len(plan["packets"]), 1)
        indices = [i for i, q in enumerate(plan["questions"]) if q.get("category") == "event-reset"]
        self.assertEqual(len(indices), 1)
        i = indices[0]
        question = plan["questions"][i]
        self.assertTrue(question["focus"])
        self.assertIn("hashchange", question["fact"])
        self.assertIn("repo/src/view.ts:2", question["fact"])
        self.assertIn(i, focus.routing(plan)[None]["checks"])
        for ref in [site["ref"] for site in question["sites"]] + question["peers"]:
            self.assertTrue(prepare.read_range(root, ref))
        for cmd in ("focus", "brief"):
            self.assertIn(question["title"], cli.send(cmd, key, "--budget", "24000"))
        self.assertIn("状態 1件", cli.send("status", key))
        payload = dict(
            checked=[p["id"] for p in plan["packets"]],
            about=cli.about(),
            checks=[dict(id=f"問い{j+1}", result="未確認", note="追加調査が必要")
                    for j, _ in enumerate(plan["questions"]) if i != j],
        )
        qid = f"問い{i+1}"
        self.assertIn(qid, cli.send("submit", key, "--finish", stdin=payload, result=2))
        self.assertFalse((root / "done.json").exists())
        rejection = dict(id=qid, result="反例なし", note="呼び出し側で解除する")
        cli.send("submit", key, "--finish", stdin=dict(checks=[rejection]), result=2)
        rejection["refs"] = ["repo/src/flags.ts:4"]
        cli.send("submit", key, "--finish", stdin=dict(checks=[rejection]))
        self.assertIn(question["title"], cli.send("list", key))
        self.assertIn("repo/src/flags.ts:4", cli.send("inspect", key, qid))
        self.assertIn("未回答の指摘はありません", cli.send("next", key))
        self.assertEqual(json.loads(cli.send("selected", key)), {})
        self.assertFalse((root / "review/decisions.jsonl").exists())
        self.commit({"flags.ts": library + "export function cancel(){started = false}\n"})
        revised = cli.send("start", "--repo", cli.REPO, "--base", "HEAD~2", "--new").split()[0]
        self.assertNotIn(question["title"], cli.send("context", revised, "questions"))
        self.assertIn(question["title"], cli.send("context", key, "questions"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
