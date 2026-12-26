"""Exercise production packet generation & mandatory question workflow using synthetic data."""

from pathlib import Path
import json
import sys
import unittest
import tempfile

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli


class GuardFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="guard-flow-")
        self.addCleanup(tmp.cleanup)
        cli.REPO = Path(tmp.name) / "repo"
        cli.RUNS = Path(tmp.name) / "runs"
        cli.REPO.mkdir()
        cli.git("init", "-q")
        cli.git("config", "user.name", "Synthetic fixture")
        cli.git("config", "user.email", "fixture@example.invalid")
        self.src = cli.REPO / "src"
        self.src.mkdir()

    def commit(self, values):
        for file, text in values.items():
            (self.src / file).write_text(text)
        cli.git("add", "--", "src")
        cli.git("commit", "-qm", "fixture")

    def test_change_and_partial_repair(self):
        old = """export type Model = { label: string | null }
export function a(m: Model){ return m.label ?? "empty" }
export function b(m: Model){ return m.label ?? "empty" }
"""
        self.commit({"models.ts": old})
        patch = """import type {Model} from "./models"
export function c(m:Model) {return m.label || "empty"}
export function d(m:Model) {return m.label || "empty"}
"""
        self.commit({"more.ts": patch})
        key = cli.start_again()

        def inspect(k):
            plan = json.loads((cli.RUNS / k / "input/plan.json").read_text())
            self.assertEqual(plan["warnings"], [])
            self.assertEqual(plan["ts_guards"]["questions"], 1)
            return next(q for q in plan["questions"] if q.get("category") == "ts-guard")

        first = inspect(key)
        self.assertEqual(first["differing"], ['""'])
        self.assertEqual(len(first["sites"]), 2)
        self.assertIn("repo/src/more.ts:3", cli.send("context", key, "questions"))
        self.assertIn("repo/src/models.ts:2", cli.send("context", key, "questions"))
        self.assertIn("異なる扱い 2か所", cli.send("status", key))
        cli.send("submit", key, stdin=dict(about=cli.about(), checked=["P1"]))
        cli.send("finish", key, result=2)
        cli.send(
            "submit",
            key,
            stdin=dict(checks=[dict(id="問い1", result="未確認", note="入力の仕様を確認する。")]),
        )
        cli.send("finish", key)
        self.assertFalse(json.loads(cli.send("selected", key)))
        self.assertIn("入力の仕様を確認する。", cli.send("list", key))
        self.commit({"more.ts": patch.replace("||", "??", 1)})
        second = cli.send("start", "--repo", cli.REPO, "--base", "HEAD~2", "--new").split()[0]
        self.assertEqual(inspect(second)["sites"], [first["sites"][1]])
        self.assertEqual(len(inspect(key)["sites"]), 2)
        self.commit({"more.ts": patch.replace("||", "??")})
        last = cli.send("start", "--repo", cli.REPO, "--base", "HEAD~3", "--new").split()[0]
        self.assertEqual(cli.send("context", last, "questions"), "該当なし")


if __name__ == "__main__":
    unittest.main(verbosity=2)
