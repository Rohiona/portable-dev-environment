"""One copied review/item ID resolves to its original sealed evidence."""

import re
import unittest

from nine_fixture import views
from test_axes import cells, group
from test_submit_finish import SubmissionFixture, cli
from prreview.core import atomic, load


class InspectId(SubmissionFixture, unittest.TestCase):
    def test_combined_id_keeps_existing_lookup_and_does_not_record_choices(self):
        self.submit(self.payload)
        original = self.history()
        for item, detail in (("chat-1", "空の一覧でも"), ("問い1", "空のとき"), ("T1", "配色の好み")):
            copied = cli.send("inspect", f"{self.key}/{item}")
            self.assertEqual(copied, cli.send("inspect", self.key, item))
            self.assertIn(detail, copied)
        self.assertEqual(original, self.history())

    def test_unregistered_malformed_and_mixed_ids_are_rejected(self):
        self.submit(self.payload)
        original = self.history()
        for parts in [
            (self.key,), (self.key+"/",), ("/chat-1",), ("../chat-1",),
            (self.key+"//chat-1",), (self.key+"/chat-1", "chat-1"),
            (self.key, self.key+"/chat-1"), (self.key+"/chat-1/extra",),
            ("other/chat-1",), (self.key+"/相談9",), (self.key+"/chat-2",),
            (self.key+"/c1",), (self.key+"/相談1 ",),
        ]:
            with self.subTest(parts=parts):
                cli.send("inspect", *parts, result=2)
        self.assertEqual(original, self.history())

    def test_legacy_consultation_preserves_links_and_only_the_requested_topic(self):
        path = self.run_dir / "input/plan.json"
        atomic(path, dict(load(path), impact=dict(groups=[group("G01")], counts=dict(rows=1))))
        row = cells()
        row["F"] = dict(result="論点", note="同じ計算を複数の場所で扱う", refs=[1, 2], topics=["相談9"])
        row["G"] = dict(result="論点", note="表示と集計の責務が重なる", refs=[1], topics=["相談1"])
        self.submit(dict(self.payload, axes={"G01":row},
                         consultations={"相談9":"共通の集計方法に寄せますか？","相談1":"表示を分離しますか？"}))
        original = self.history()
        output = cli.send("inspect", f"{self.key}/相談9")
        self.assertEqual(output, cli.send("inspect", self.key, "相談9"))
        for term in ("共通の集計方法", "G01F", "DRY", "論点", "同じ計算",
                     "before/src/items.ts:2", "repo/src/items.ts:2"):
            self.assertIn(term, output)
        self.assertNotIn("表示を分離", output)
        self.assertNotIn("表示と集計", output)
        self.assertEqual(original, self.history())
        work = self.run_dir / "work.jsonl"
        work.write_text(work.read_text().replace("共通の集計方法", "更新後の集計方法"))
        self.assertIn("一致しません", cli.send("inspect", f"{self.key}/相談9", result=2))


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "install the pinned graph runtime")
class GraphInspectId(unittest.TestCase):
    def test_same_topic_id_in_different_reviews(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        (cli.REPO / "src/choose.ts").write_text("export const choose = (n:number) => n + 1\n")
        cli.git("add", "--", "src/choose.ts")
        cli.git("commit", "-qm", "choose")
        keys = []
        for label in ("手入力", "自動設定"):
            opening = cli.send("start", "--graph", "--brief", "--new", "--repo", cli.REPO, "--base", "HEAD~")
            key = opening.split()[0]
            turn = lambda text: re.search(r"受付符号 ([a-f0-9]{16})", text)[1]
            card = cli.send("submit", key, stdin=dict(turn=turn(opening),about=dict(change="数値の選択", know=[])))
            decisions = views("E1")
            note = dict(result="論点", note=f"{label}で入力値を加算する。",topics=["相談9"])
            decisions["E1"]["H"] = dict(note,refs=[1])
            cli.send("submit", key, stdin=dict(turn=turn(card), reviews={"E1":note}, views=decisions,
                     consultations={"相談9":f"{label}では1から数えますか？"}))
            cli.send("finish", key)
            keys.append(key)
        self.assertNotEqual(*keys)
        for key, label, other in zip(keys, ("手入力", "自動設定"), ("自動設定", "手入力")):
            output = cli.send("inspect", key + "/相談9")
            for term in (key+"/相談9", label+"では1から", "E1/H", "インターフェース境界", "論点",
                         label+"で入力値", "repo/src/choose.ts:1"):
                self.assertIn(term, output)
            self.assertNotIn(other, output)


if __name__ == "__main__":
    unittest.main()
