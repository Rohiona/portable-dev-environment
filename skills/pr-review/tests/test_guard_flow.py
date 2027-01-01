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
        open_check = dict(id="問い1", result="未確認", note="入力の仕様を確認する。")
        refused = cli.send("submit", key, stdin=dict(checks=[dict(open_check, occurs="ない")]), result=2)
        self.assertIn("利用先ごとの行き先が付いた問いだけで使います", refused)
        cli.send("submit", key, stdin=dict(checks=[open_check]))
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
        self.assertIn("分岐・結果の差 1問", cli.send("status", key))
        self.assertIn("静的候補", shown_text)
        self.assertIn("追跡", cli.send("status", key))
        overview = cli.send("context", key, "slices")
        for t in found[0]["trace"]:
            self.assertIn(t["ref"], overview)
            detail = cli.send("context", key, t["sliceId"])
            self.assertIn(t["ref"], detail)
            self.assertIn("入力引数", detail)
            self.assertIn("戻り値", detail)
            self.assertIn("変更前", detail)
        self.assertIn("指定の値の追跡記録", cli.send("context", key, "S999", result=2))
        # The question says where to read each caller, and a denial answers caller by caller.
        self.assertIn("repo/src/shown.ts:3　利用先の範囲 2-6 行。判定の行 3、4、5。null のとき 4 行へ入る。", shown_text)
        self.assertIn("repo/src/draft.ts:3　利用先の範囲 2-4 行。", shown_text)
        n = plan["questions"].index(found[0]) + 1
        deny = dict(id=f"問い{n}", result="反例なし", note="下書きの数は表示の有無を変えない。")
        absent = dict(deny, note="repo/src/draft.ts:3 に空の値は入ってこない。")
        said = cli.send("submit", key, stdin=dict(checks=[absent]), result=2)
        self.assertIn("outcomes に利用先ごとの結果と根拠の行が必要です", said)
        self.assertIn("入ってこないことは、反例なしの理由になりません", said)
        places = [
            dict(site="repo/src/shown.ts:3", result="null なら 0 を返す。", refs=["repo/src/shown.ts:4"]),
            dict(site="repo/src/draft.ts:3", result="null でも 2 を返す。", refs=["repo/src/draft.ts:3"]),
        ]
        full = dict(deny, outcomes=places, reason="目的が違う", occurs="不明")
        elsewhere = dict(places[1], refs=["repo/src/kind.ts:2"])
        for change, why in (
            (dict(outcomes=places[:1]), "outcomes に次の利用先がありません。repo/src/draft.ts:3"),
            (dict(outcomes=[places[0], elsewhere]), "範囲 repo/src/draft.ts:2-4 の行がありません"),
            (dict(outcomes=[places[0], dict(places[1], result="不明")]), "最後に何が起きるか"),
            (dict(reason="入ってこない"), "reason は「結果が同じ」「目的が違う」のどちらか"),
            (dict(occurs="来ない"), "occurs に"),
        ):
            self.assertIn(why, cli.send("submit", key, stdin=dict(checks=[{**full, **change}]), result=2))
        log = cli.RUNS / key / "review/chat/out.jsonl"
        last = lambda: [e for e in map(json.loads, log.read_text().splitlines()) if e["t"] == "check"][-1]
        # A caller that could not be followed stays open, with what was followed so far.
        partial = dict(id=f"問い{n}", result="未確認", note="下書きの先を追えていない。", outcomes=places[:1], occurs="ない")
        cli.send("submit", key, stdin=dict(checks=[partial]))
        self.assertEqual(last()["result"], "未確認")
        self.assertIn("［その値が返る入力は「ない」］　repo/src/shown.ts:3＝null なら 0 を返す。（repo/src/shown.ts:4）", last()["note"])
        cli.send("submit", key, stdin=dict(checks=[full]))
        self.assertEqual(last()["result"], "反例なし")
        self.assertIn("下書きの数は表示の有無を変えない。　［目的が違う。その値が返る入力は「不明」］", last()["note"])
        self.assertIn("／repo/src/draft.ts:3＝null でも 2 を返す。（repo/src/draft.ts:3）", last()["note"])
        # A caller that only joins the others raises nothing.
        self.commit({"draft.ts": draft.replace('kind(v) === "photo" ? 1 : 2', '!kind(v) ? 0 : kind(v) === "photo" ? 1 : 2')})
        again = cli.send("start", "--repo", cli.REPO, "--base", "HEAD~2", "--new").split()[0]
        plan = json.loads((cli.RUNS / again / "input/plan.json").read_text())
        self.assertEqual(plan["return_use"]["questions"], 0)
        self.assertFalse([q for q in plan["questions"] if q.get("category") == "return-use"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
