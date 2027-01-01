"""Run entirely on synthetic snapshots and inputs. No external reviewers or posting."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli
from prreview import store_docs


class ObservationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="observations-")
        self.addCleanup(tmp.cleanup)
        cli.REPO = Path(tmp.name) / "repo"
        cli.RUNS = Path(tmp.name) / "runs"
        cli.REPO.mkdir()

    def test_schema_evidence(self):
        folder = cli.REPO / "docs"
        folder.mkdir()
        doc = folder / "model.md"
        item = dict(
            ref="repo/src/save.ts:2", collection="_jobs", idField="id", fields=["id", "label"]
        )

        def check(text):
            doc.write_text(text)
            return store_docs.questions(cli.REPO, [item, {**item, "ref": "repo/src/save.ts:3"}])

        (q,) = check("Docs\nThe _jobs collection is used here.")
        self.assertEqual(q["peers"], ["repo/docs/model.md:2"])
        self.assertEqual(len(q["sites"]), 2)
        self.assertTrue(check("_jobs log\n## Unrelated\nid string label string"))
        self.assertTrue(check("_jobs_v2\nid string label string"))
        self.assertTrue(check("_jobs\nid string"))
        self.assertFalse(check("## _jobs\nid string\nlabel string"))
        self.assertFalse(store_docs.questions(cli.REPO, []))

    def start(self):
        cli.git("init", "-q")
        cli.git("config", "user.name", "Local fixture")
        cli.git("config", "user.email", "offline@example.invalid")
        src = cli.REPO / "src"
        src.mkdir()
        (src / "items.ts").write_text("export const sample = 1\nexport const other = 2\n")
        (src / "Panel.tsx").write_text(
            "export default function Panel(){return <h2>Overview</h2>}\n"
        )
        cli.git("add", "src")
        cli.git("commit", "-qm", "base")
        (src / "Screen.tsx").write_text(
            'import Panel from "./Panel"\nexport default function Screen(){return <main><h1>Overview</h1><Panel/></main>}\n'
        )
        cli.git("add", "src")
        cli.git("commit", "-qm", "change")
        key = cli.start_again()
        plan = json.loads((cli.RUNS / key / "input/plan.json").read_text())
        self.assertFalse(plan["warnings"])
        self.assertEqual([x["kind"] for x in plan["questions"]], ["画面"])
        return key

    def test_omission_review_and_recovery(self):
        key = self.start()
        payload = dict(
            checked=["P1"],
            about=cli.about(),
            omitted=[
                dict(title="配色の好み", note="規約や要件にはない", refs=[]),
                dict(
                    title="動きについてのメモ",
                    refs=["repo/src/items.ts:1"],
                    note="現在の使い方では到達しない",
                ),
            ],
        )
        for change in (
            {"refs": None},
            {"refs": ["repo/src/items.ts:99"]},
            {"note": "なし"},
            {"note": " "},
        ):
            cli.send(
                "submit", key, stdin={"omitted": [{**payload["omitted"][1], **change}]}, result=2
            )
        cli.send("submit", key, stdin=payload)
        cli.send("finish", key, result=2)
        check = dict(
            id="問い1",
            result="反例なし",
            note="片方の要素だけが表示される例",
            refs=["repo/src/Screen.tsx:2"],
        )
        for bad in (
            {"note": "なし"},
            {"refs": None},
            {"refs": ["repo/src/Screen.tsx:78"]},
            {"findings": ["missing"]},
        ):
            cli.send("submit", key, stdin={"checks": [{**check, **bad}]}, result=2)
        both = {**payload, "checks": [check]}
        for _ in range(2):
            cli.send("submit", key, stdin=both)
        cli.send("finish", key)
        text = cli.send("list", key)
        self.assertEqual(text.count("配色の好み"), 1)
        self.assertEqual(text.count("動きについてのメモ"), 1)
        self.assertIn("問い1", text)
        self.assertIn("見出し", text)
        self.assertIn("repo/src/Panel.tsx:1", cli.send("inspect", key, "問い1"))
        self.assertIn("repo/src/items.ts:1", cli.send("inspect", key, "T2"))
        self.assertIn("配色の好み", cli.send("inspect", key, "T1"))
        self.assertIn("未回答の指摘はありません", cli.send("next", key))
        self.assertFalse(json.loads(cli.send("selected", key)))
        cli.send("answer", key, "問い1", "fix", "unseen", result=2)
        candidate = cli.finding(refs=["repo/src/Screen.tsx:2"], title="両方の見出しの併記は意図どおりか",
                                kind="抜け", decide="両方表示するか", now="両方の見出しがある。",
                                undecided="重複を許容するか")
        for field in ("weight", "happens", "recover", "purpose"):
            candidate.pop(field)
        candidate.pop("key")
        cli.send("amend", key, "問い1", "--reason", "同時に表示される", stdin=candidate)
        cli.send("amend", key, "問い1", "--reason", "再送", stdin=candidate, result=2)
        self.assertIn("候補外 2件", cli.send("status", key))
        cli.send("probe", key, "chat-1", stdin=dict(fact="見出しとPanelを併記", basis="repo/src/Screen.tsx:2"))
        self.assertIn("両方の見出し", cli.send("next", key))
        self.assertFalse(json.loads(cli.send("selected", key)))
        cli.send("answer", key, "V1", "ask", "意図を確認")
        cli.send(
            "amend", key, "T2", "--reason", "条件を確認", stdin={**candidate, "title": "別の動き"}
        )
        self.assertEqual(set(json.loads(cli.send("selected", key))), {"chat-1"})
        self.assertIn("未回答 1件", cli.send("status", key))

    def test_retrying_bad_memo_preserves_good_candidate(self):
        key = self.start()
        message = cli.send(
            "submit",
            key,
            stdin={
                "findings": [cli.finding()],
                "omitted": [{"title": "確認先", "note": "資料がない", "refs": ["repo/unknown.ts:1"]}],
            },
            result=2,
        )
        self.assertIn("omitted", message)
        self.assertIn("未回答 1件", cli.send("status", key))
        check = dict(id="問い1", result="未確認", note="画面での表示を調べる。")
        cli.send(
            "submit",
            key,
            stdin=dict(
                about=cli.about(),
                checked=["P1"],
                checks=[check],
                omitted=[
                    dict(title="同名", note="設定を確認する", refs=[f"repo/src/items.ts:{n}"])
                    for n in (1, 2)
                ] + [dict(title="確認先", note="資料がない", refs=[])],
            ),
        )
        cli.send("finish", key)
        self.assertIn("repo/src/items.ts:1", cli.send("inspect", key, "T1"))
        self.assertIn("repo/src/items.ts:2", cli.send("inspect", key, "T2"))
        self.assertFalse(json.loads(cli.send("selected", key)))

    def test_pending_and_linked(self):
        key = self.start()
        check = dict(id="問い1", result="未確認", note="同時に出る条件を要調査")
        cli.send("submit", key, stdin=dict(checked=["P1"], about=cli.about(), checks=[check]))
        cli.send("finish", key)
        self.assertIn("未確認の論点 1件", cli.send("status", key))
        self.assertIn("要調査　問い1", cli.send("list", key))
        item = cli.finding()
        item.pop("key")
        cli.send("amend", key, "問い1", "--reason", "別途確認", stdin=item)
        self.assertIn("未確認の論点 0件", cli.send("status", key))


if __name__ == "__main__":
    unittest.main(verbosity=2)
