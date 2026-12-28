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

    def test_callers_of_one_function(self):
        kind = """export function kind(v?: string): "stock" | "photo" | null {
  if (!v) return null
  return v[0] === "/" ? "stock" : v[0] === "h" ? "photo" : null
}
"""
        self.commit({"kind.ts": kind})
        shown = """import { kind } from "./kind"
export function shown(v?: string) {
  const k = kind(v)
  if (k === null) return 0
  return k === "photo" ? 1 : 2
}
"""
        draft = """import { kind } from "./kind"
export function draft(v?: string) {
  return kind(v) === "photo" ? 1 : 2
}
"""
        self.commit({"shown.ts": shown, "draft.ts": draft})
        key = cli.start_again()
        plan = json.loads((cli.RUNS / key / "input/plan.json").read_text())
        self.assertEqual(plan["warnings"], [])
        self.assertEqual(plan["return_use"], dict(functions=1, wide=0, sites=2, questions=1, pairs=1))
        found = [q for q in plan["questions"] if q.get("category") == "return-use"]
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["focus"])
        self.assertEqual(found[0]["pairs"], [["null", '"stock"']])
        shown_text = cli.send("context", key, "questions")
        for ref in ("repo/src/kind.ts:1", "repo/src/shown.ts:3", "repo/src/draft.ts:3"):
            self.assertIn(ref, shown_text)
        self.assertIn("分け方が異なる関数 1件", cli.send("status", key))
        # A caller that only joins the others raises nothing.
        self.commit({"draft.ts": draft.replace('kind(v) === "photo" ? 1 : 2', '!kind(v) ? 0 : kind(v) === "photo" ? 1 : 2')})
        again = cli.send("start", "--repo", cli.REPO, "--base", "HEAD~2", "--new").split()[0]
        plan = json.loads((cli.RUNS / again / "input/plan.json").read_text())
        self.assertEqual(plan["return_use"]["questions"], 0)
        self.assertFalse([q for q in plan["questions"] if q.get("category") == "return-use"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
