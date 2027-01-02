"""A changed test still identifies an unchanged target and its independent production input."""

import json
import unittest

import test_cli as cli
from nine_fixture import views
from prreview.core import load


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "Install the optional graph runtime before testing the native join")
class Reverse(unittest.TestCase):
    def test_test_only_edit_does_not_assert_production_coverage(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        src = cli.REPO / "src"
        (src / "format.ts").write_text("""
export const label = (row: {kind:string}, choices: {word:string}) => {
  if (row.kind === "A") return choices.word
  return "other"
}
""")
        (src / "page.ts").write_text("""
import { useTranslation } from "react-i18next"
import { label as build } from "./format"
export function show(model: {kind:string}) {
  const { t } = useTranslation("cards")
  return build(model, {word:t("button.save")})
}
""")
        test = src / "format.test.ts"
        test.write_text("""
import { label as display } from "./format"
const words = {word: "old"}
it("chooses word", () => {
  expect(display({kind:"A"}, words)).toBe("old")
})
""")
        cli.git("add", "--", "src/format.ts", "src/page.ts", "src/format.test.ts")
        cli.git("commit", "-q", "-m", "previous")
        test.write_text(test.read_text().replace('"old"', '"new"'))
        cli.git("add", "--", "src/format.test.ts")
        cli.git("commit", "-q", "-m", "test only")
        key = cli.send("start", "--graph", "--base", "HEAD~", "--repo", cli.REPO, "--focus").split()[0]
        db = json.loads(cli.send("graph", key, "--json"))
        self.assertEqual(db["schema"], 8)
        self.assertGreater(db["whole"]["stats"]["repo"]["parsed"], 0)
        results = db["contracts"]
        for side in ("before","repo"):
            rec, = results["origins"][side]
            self.assertEqual(rec["name"],"label")
            self.assertFalse(rec["implementationChanged"])
            self.assertEqual(rec["assertions"][0]["fixture"]["site"]["line"],3)
            self.assertEqual(results[side]["tests"]["direct"],0)
        match, = results["contrasts"]
        self.assertEqual(match["previous"], "old")
        self.assertEqual(match["fixture"]["value"], "new")
        self.assertEqual(match["sources"][0]["lookup"]["key"], "button.save")
        self.assertTrue(match["groups"])
        self.assertIn("実際の翻訳",cli.send("context",key,"questions"))
        self.assertIn("入力の一部は未確定",cli.send("context",key,"contracts"))
        plan = load(cli.RUNS/key/"input/plan.json")
        payload = dict(
            about=cli.about(), findings=[],
            checks=[dict(id=f"問い{i+1}",result="未確認",note="表示の統合試験の対象範囲は未確認")
                    for i in range(len(plan["questions"]))],
            reviews={c["id"]:dict(result="未確認",note="辞書の値を利用する画面の動作が未確認")
                     for c in plan["extraction"]["cards"]})
        questions = [q["id"] for q in payload["checks"]]
        cells = views(*payload["reviews"], *questions, value="保存ボタンの文言")
        # A complete card cannot stand in for an unanswered question in the same batch.
        partial = dict(cells)
        del partial[questions[-1]]
        cli.send("submit", key, "--finish", stdin=dict(payload, views=partial), result=2)
        cli.send("finish", key, result=2)
        self.assertFalse((cli.RUNS/key/"done.json").exists())
        cli.send("submit", key, "--finish", stdin=dict(payload, views=cells))
        listing = cli.send("list",key)
        self.assertIn("実際の翻訳",listing)
        self.assertIn("掲載漏れ 0件",listing)


if __name__ == "__main__":
    unittest.main()
