"""Exercise the public review workflow using only an offline Git repository."""

import json
import shutil
import unittest

import test_cli as cli
from test_builds import TREE
from test_cli import send


def template(**overrides):
    return dict(
        dict(
            entry="src/items.ts",
            symbol="count",
            basis="desc.md:1",
            problem=dict(args=[[]], expected=0, failure=1),
            control=dict(args=[[3]], expected=1),
        ),
        **overrides,
    )


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cli.setUpModule()
        cls.addClassCleanup(cli.tearDownModule)
        # Create one pair of git trees. Tests receive independent copies of the frozen run.
        custom = {
            **TREE,
            "src/items.ts": 'import { amount } from "./amount"\nexport function count(x:number[]){return amount(x)}\n',
            "src/amount.ts": "export const amount = (x:number[]) => x.length",
            "src/notify.ts": 'import { emit } from "channel"\n'
            'export async function notify(flag:boolean){if(flag) { console.warn("send"); emit("ping"); }}',
            "src/alias.ts": 'import { amount } from "@/amount"\nexport const count = (x:number[]) => amount(x)',
            "src/missing.ts": 'import { load } from "unavailable"\nexport const count = () => load()',
        }
        for file, body in custom.items():
            path = cli.REPO / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        cli.git("add", "--", ".")
        cli.git("commit", "-qm", "before")
        path = cli.REPO / "src/math"
        path.mkdir()
        (cli.REPO / "src/math.ts").rename(path / "index.ts")
        (cli.REPO / "src/amount.ts").write_text(custom["src/amount.ts"] + " || 1")
        cli.git("add", "--", "src")
        cli.git("commit", "-qm", "after")
        cls.frozen = cli.RUNS / cli.start_again()

    def setUp(self):
        self.key = self._testMethodName
        self.run = cli.RUNS / self.key
        shutil.copytree(self.frozen, self.run)

    def finish(self, *entries):
        plan = json.loads((self.run / "input/plan.json").read_text())
        checks = [
            dict(id=f"問い{i + 1}", result="未確認", note="確認中。")
            for i in range(len(plan["questions"]))
        ]
        send(
            "submit",
            self.key,
            "--finish",
            stdin=dict(
                about=cli.about(),
                checked=[p["id"] for p in plan["packets"]],
                checks=checks,
                findings=list(entries) or [cli.finding()],
            ),
        )

    def probe(self, spec, item="chat-1", result=0):
        return send("probe", self.key, item, stdin=spec, result=result)

    def entry(self, key="chat-1"):
        return json.loads(send("evidence", self.key, key))[-1]

    def assert_only_unfinished(self, item, *details):
        view = send("next", self.key)
        for text in ("今提示できる指摘はありません", "改善課題", "未確認", item, *details):
            self.assertIn(text, view)
        self.assertNotRegex(view, r"【V\d+・")

    def test_proof_gate_and_revision(self):
        self.probe(template(), result=2)
        self.finish(cli.finding(), cli.finding(key="next", title="別の表示"))
        self.assertIn("再現済み", self.probe(template()))
        self.assertIn("chat-2", send("next", self.key, result=2))
        send("resume", self.key, result=2)
        shown = self.probe(dict(blocked="実機が必要", setup="検証端末を用意する"), "chat-2")
        self.assertIn("改善課題", shown)
        self.assertNotIn("一問一答に進めません", shown)
        # Only the verified item gets a view. Keep the other item and its reason visible.
        view = send("next", self.key)
        for text in ("【V1・chat-1】", "今回から", "改善課題", "未確認",
                     "chat-2", "別の表示", "実機が必要", "検証端末"):
            self.assertIn(text, view)
        self.assertIn("【chat-1】", send("resume", self.key))
        self.assertIn("実機が必要", send("next", self.key, "chat-2", result=2))
        self.assertIn("検証で結論が出ていないもの 1件", send("status", self.key))
        self.assertEqual(json.loads(send("usage", self.key))["verification"]["unfinished"], ["chat-2"])
        rec = self.entry()
        proof = rec["proof"]
        self.assertIn("src/amount.ts", proof["repo"]["sources"])
        self.assertIn("typescript", proof["tools"])
        self.assertEqual(proof["before"]["actual"], 0)
        self.assertEqual(proof["repo"]["actual"], 1)
        self.assertEqual(proof["repo"]["observations"], proof["repo"]["replay"])
        self.assertIn("再現済み", send("probe", self.key, "chat-1", "--replay"))
        self.assertNotEqual(rec["id"], self.entry()["id"])
        send("answer", self.key, "V1", "fix", "依頼", result=2)
        self.assertIn("【chat-1】", send("resume", self.key))
        self.assertIn("V2", send("next", self.key))
        answered = send("answer", self.key, "V2", "fix", "依頼")
        for text in ("未確認の改善課題", "chat-2", "実機が必要"):
            self.assertIn(text, answered)
        self.assert_only_unfinished("chat-2", "実機が必要")
        self.assertEqual(self.entry("chat-2")["event"], "probe")
        self.assertIn("再現済み", send("selected", self.key))
        send("change", self.key, "chat-1", "ask", "質問に変える")
        self.assertIn("再現済み", send("selected", self.key))
        self.probe(template(), result=2)
        send(
            "amend", self.key, "chat-1", "--reason", "別の条件を確認", stdin=dict(when="全員が対象")
        )
        self.assertIn("chat-1", send("next", self.key, result=2))
        self.assertEqual(json.loads(send("selected", self.key)), {})
        send("probe", self.key, "chat-1", "--replay", result=2)
        self.assertIn("検証前", send("list", self.key, result=2))
        self.assertIn("検証端末", send("inspect", self.key, "chat-2"))

    def test_only_explicit_defer_sets_an_unfinished_probe_aside(self):
        self.finish(cli.finding(), cli.finding(key="next", title="別の表示"))
        self.probe(template())
        self.probe(dict(blocked="実機が必要", setup="検証端末を用意する"), "chat-2")
        send("defer", self.key, "chat-1", "--reason", "確認済みの指摘は保留にできない", result=2)
        send("defer", self.key, "chat-2", "--reason", " ", result=2)
        self.assertIn(
            "本人の判断で保留",
            send("defer", self.key, "chat-2", "--reason", "実機は後日確かめる"),
        )
        send("defer", self.key, "chat-2", "--reason", "二度目", result=2)
        self.assertEqual(json.loads(send("usage", self.key))["verification"]["unfinished"], [])
        self.assertEqual(self.entry("chat-2")["event"], "defer")
        notice, question = send("next", self.key).split("【V1・chat-1】")
        self.assertIn("本人の判断で保留", notice)
        self.assertIn("実機は後日確かめる", notice)
        self.assertNotIn("別の表示", question)
        self.assertIn("検証端末", send("list", self.key))

    def test_refutation_needs_positive_basis_and_can_reopen(self):
        self.finish(cli.finding(when="2件渡す場合", title="2件でも必ず3件になる"))
        ok = template(problem=dict(args=[[1, 2]], expected=2, failure=3), assertion="always")
        negative = dict(
            ok, refute=dict(reason="2件ならそのまま件数を返す。", source="repo/src/items.ts:2")
        )
        self.probe(negative, result=2)
        unseen = self.probe(ok)
        self.assertIn("未確認", unseen)
        # The check ran and the problem did not appear. That is a result, so the review goes on.
        self.assertIn("試した条件では起きず", unseen)
        self.assertNotIn("一問一答に進めません", unseen)
        self.assertIn("今提示できる指摘はありません", send("next", self.key))
        self.assertIn("反証済み", self.probe(negative))
        self.assertIn("2件なら", send("list", self.key))
        self.assertIn("今提示できる指摘はありません", send("next", self.key))
        send("reopen", self.key, "chat-1", "--reason", "空の条件も検証")
        self.assertIn("再調査", send("evidence", self.key))
        self.assert_only_unfinished("chat-1", "再調査", "空の条件も検証")
        self.probe(template())
        self.assertIn("V1", send("next", self.key))

    def test_mock_call_count_and_log(self):
        self.finish(
            cli.finding(
                refs=["repo/src/notify.ts:2"],
                before_answer="はい",
                before_refs=["before/src/notify.ts:2"],
            )
        )
        spec = template(
            entry="src/notify.ts",
            symbol="notify",
            problem=dict(args=[False], expected=1, failure=0),
            control=dict(args=[True], expected=1),
            mocks={"channel": {"emit": {"return": None}}},
            watch={"module": "channel", "symbol": "emit"},
        )
        self.probe(spec, result=2)
        spec.update(condition="通知先の呼び出しだけ観測", mock_basis="repo/src/notify.ts:1")
        self.assertIn("呼び出し順", self.probe(spec))
        spec["control"]["calls"] = [
            dict(module="channel", symbol="emit", args=["ping"], threw=False)
        ]
        self.assertIn("警告", self.probe(spec))
        spec["control"]["logs"] = [dict(level="warn", text="send")]
        self.assertIn("条件付き再現", self.probe(spec))
        self.assertIn("模擬の出典", send("next", self.key))

    def test_shortcuts_and_tampering(self):
        self.finish()
        for spec in (
            dict(fact="空は1件", basis="desc.md:1"),
            template(command="run"),
            template(files=["../src/items.ts"]),
            template(basis="desc.md:90"),
            template(control=dict(args=[[]], expected=0)),
            template(
                mocks={"./amount": {"amount": {"return": 1}}},
                condition="仮定",
                mock_basis="desc.md:1",
            ),
            template(problem=dict(args=[[]], expected=1, failure=1)),
        ):
            self.probe(spec, result=2)
        self.assertEqual(json.loads(send("evidence", self.key, "chat-1")), [])
        self.assertIn("未確認", self.probe(template(control=dict(args=[[3]], expected=True))))
        (self.run / "input/repo/src/amount.ts").write_text("export const amount = () => 1")
        self.probe(template(), result=2)
        (self.run / "input/tree-id.json").write_text("{}")
        self.probe(template(), result=2)

    def test_different_history_needs_amendment(self):
        self.finish(cli.finding(before_answer="はい"))
        self.assertIn("訂正後", self.probe(template()))
        self.assertEqual(self.entry()["state"], "未確認")
        # The problem was observed but the record cannot be judged as written. Do not drop it.
        self.assert_only_unfinished("chat-1", "判定できず", "訂正後")

    def test_same_result_before_needs_a_control_that_differs(self):
        self.finish()
        one = dict(args=[[3]], expected=0, failure=1)
        # Both versions return 1 for one item and 2 for two. The earlier fault is shown.
        self.assertIn("訂正後", self.probe(template(problem=one, control=dict(args=[[3, 4]], expected=2))))
        self.assertEqual(self.entry()["proof"]["comparison"], "以前から")
        # The control is expected to return what the failure returns. A version that never
        # handled the case returns that too, so the earlier run settles nothing.
        said = self.probe(template(problem=one, control=dict(args=[[5]], expected=1)))
        self.assertIn("変更前の制約 変更前も観測は同じ。", said)
        entry = self.entry()
        self.assertEqual((entry["state"], entry["proof"]["before"]["state"]), ("再現済み", "問題を観測"))
        self.assertEqual(entry["proof"]["comparison"], "比較不可")

    def test_inherited_paths_are_loaded_from_the_same_snapshot(self):
        self.finish(cli.finding(refs=["repo/src/alias.ts:2"]))
        self.assertIn("再現済み", self.probe(template(entry="src/alias.ts")))
        self.assertEqual(
            set(self.entry()["proof"]["repo"]["sources"]),
            {"src/tsconfig.json", "base.json", "src/alias.ts", "src/amount.ts"},
        )

    def test_missing_dependency_is_not_refutation(self):
        self.finish(cli.finding(refs=["repo/src/missing.ts:2"]))
        shown = self.probe(template(entry="src/missing.ts"))
        # Name the import and what it must provide, so the script can be corrected at once.
        for text in ("未確認", "実行未完了", '"unavailable"（load）', "src/missing.ts", "改善課題"):
            self.assertIn(text, shown)
        self.assertNotIn("一問一答に進めません", shown)
        self.assertIn("missing dependency", send("list", self.key))
        send("more", self.key, "chat-1", result=2)
        self.assert_only_unfinished("chat-1", '"unavailable"（load）')

    def test_document_only(self):
        self.finish(
            cli.finding(
                size="コードは変えない",
                touch=["desc.md:1"],
                refs=["desc.md:1"],
                tests="足さなくてよい",
                fix="説明に条件を記す。",
            )
        )
        self.probe(dict(fact="0件の条件が書かれていない", basis="desc.md:2"), result=2)
        self.assertIn(
            "資料照合", self.probe(dict(fact="0件の条件が書かれていない", basis="desc.md:1"))
        )
        self.assertIn("資料照合", send("next", self.key))

    def test_build_from_analysis_to_display(self):
        self.finish(cli.finding(refs=["repo/src/use.ts:1"]))
        self.assertIn("B1 ビルド", send("context", self.key, "questions"))
        self.assertIn("src/math/index.ts", send("context", self.key, "builds"))
        spec = dict(build="B1", basis="repo/worker/compile.js:6")
        self.probe(dict(spec, build="B99"), result=2)
        self.assertIn("条件付き再現", self.probe(spec))
        rec = self.entry()["proof"]
        self.assertEqual(rec["repo"], rec["replay"])
        self.assertTrue(rec["repo"]["fixedFailed"] and rec["repo"]["controlPassed"])
        self.assertIn("全体ビルドは未確認", send("next", self.key))

    def test_legacy_runs_retain_prior_rules(self):
        meta = self.run / "source.json"
        before = json.loads(meta.read_text())
        before.pop("verification")
        meta.write_text(json.dumps(before))
        self.finish()
        self.assertIn("旧形式", send("status", self.key))
        self.assertIn("V1", send("next", self.key))
        self.probe(template(), result=2)


if __name__ == "__main__":
    unittest.main()
