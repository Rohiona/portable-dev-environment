"""One issued item at a time, across real CLI calls on a local graph fixture."""

import json
import re
import unittest

import test_cli as cli
from nine_fixture import views
from prreview.core import atomic, lines, load


TARGET = re.compile(r"今回の対象 (概要|E[0-9]+|問い[0-9]+)")
TURN = re.compile(r"受付符号 ([0-9a-f]{16})")


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "install the pinned optional graph runtime with scripts/install_graph.py")
class ReviewSequence(unittest.TestCase):
    def setUp(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        src = cli.REPO / "src"
        (src / "choices.ts").write_text("""
function choose({kind}: {kind: string}) {
  switch (kind) {
    case 'cold': return { n: 1 }
    case 'warm': return { n: 2 }
    default: return { n: 0 }
  }
}
export function run(row: {kind: string}) {
  const {n: chosen} = choose(row)
  if (row.kind === 'cold') return chosen + 1
  if (row.kind === 'warm') return chosen + 2
  return -1
}
""")
        (src / "labels.ts").write_text("export const labels = ['cold', 'warm']\n")
        cli.git("add", "--", "src/choices.ts", "src/labels.ts")
        cli.git("commit", "-q", "-m", "temperature choices")

    def ticket(self, text):
        labels, tokens = set(TARGET.findall(text)), set(TURN.findall(text))
        self.assertEqual(len(labels), 1, text)
        self.assertEqual(len(tokens), 1, text)
        return labels.pop(), tokens.pop()

    def reject_incomplete(self, key, item, answer):
        run = cli.RUNS / key
        records = (run / "work.jsonl", run / "review/chat/out.jsonl", run / "review/sequence.json")
        saved = {p: p.read_bytes() for p in records}
        cells = answer["views"][item]
        missing = dict(cells)
        del missing["J"]
        invalid = {
            "missing axis": missing,
            "extra axis": dict(cells, K=dict(cells["A"], note="件数の上限が未定。")),
            "blank": dict(cells, J=dict(cells["J"], note="  ")),
            "generic": dict(cells, J=dict(cells["J"], note="問題なし")),
            "repeated": dict(cells, J=dict(cells["J"], note=cells["A"]["note"])),
            "bad reference": dict(cells, J=dict(cells["J"], refs=[99999])),
            "forged aggregate": {axis: dict(cell, result="懸念なし") for axis, cell in cells.items()},
        }
        cli.send("submit", key, stdin={k: v for k, v in answer.items() if k != "views"}, result=2)
        for reason, bad in invalid.items():
            with self.subTest(item=item, reason=reason):
                cli.send("submit", key, stdin=dict(answer, views={item: bad}), result=2)
        cli.send("finish", key, result=2)
        self.assertFalse((run / "done.json").exists())
        self.assertEqual(saved, {p: p.read_bytes() for p in records})
        self.assertEqual(self.ticket(cli.send("resume", key)), (item, answer["turn"]))

    def test_ordered_review_and_recovery(self):
        description = "温度ごとの件数表示を変更する。\n" + "温度を二種類に分ける。\n" * 200
        key, page = cli.send("start", "--graph", "--repo", cli.REPO, "--base", "HEAD~",
                             "--brief", "--budget", 1000, "--description", description).split("\n", 1)
        run = cli.RUNS / key
        plan = load(run / "input/plan.json")
        cards = {c["id"]: c["file"] for c in plan["extraction"]["cards"]}
        questions = {f"問い{i}": q["title"] for i, q in enumerate(plan["questions"], 1)}
        self.assertEqual(list(cards), ["E1", "E2"])
        self.assertIn("共通入力", [q["kind"] for q in plan["questions"]])

        # Even an in-range page cannot be used to jump over an unread page.
        self.assertEqual(set(TARGET.findall(page)), {"概要"})
        self.assertNotRegex(page, TURN)
        count = re.search(r"【資料 1/(\d+)】", page)
        self.assertIsNotNone(count)
        pages = int(count[1])
        self.assertGreaterEqual(pages, 3)
        cli.send("brief", key, "--page", 3, "--budget", 1000, result=2)
        cli.send("finish", key, result=2)
        overview = [page]
        for number in range(2, pages + 1):
            self.assertIn(f"--page {number}", page)
            self.assertNotRegex(page, TURN)
            page = cli.send("brief", key, "--page", number, "--budget", 1000)
            self.assertIn(f"【資料 {number}/{pages}】", page)
            overview.append(page)
        self.assertIn("reviews", "".join(overview))
        self.assertRegex("".join(overview), r"\bviews\b")
        for title in questions.values():
            self.assertNotIn(title, "".join(overview))
        label, token = self.ticket(page)
        self.assertEqual(label, "概要")
        about = dict(change="温度ごとの件数表示を変更する。", know=[])
        opening = dict(turn=token, about=about)
        note = dict(result="未確認", note="温度の区分ごとの期待値は確認中")
        guessed = ("0" if token[0] != "0" else "1") + token[1:]
        for bad in (dict(about=about), dict(turn=guessed, about=about),
                    dict(opening, views=views("概要")),
                    dict(turn=token, reviews={"E1": note}), dict(opening, reviews={"E1": note})):
            cli.send("submit", key, stdin=bad, result=2)
        current = cli.send("submit", key, stdin=opening)
        first = self.ticket(current)
        self.assertIn("A 改修後に不具合が発生している可能性", current)
        self.assertEqual(first[0], "E1")
        self.assertNotEqual(first[1], token)
        stored = {p: p.read_bytes() for p in (run / "work.jsonl", run / "review/chat/out.jsonl")}
        cli.send("submit", key, stdin=opening)
        self.assertEqual(stored, {p: p.read_bytes() for p in stored})
        self.assertEqual(self.ticket(cli.send("resume", key)), first)
        self.assertEqual(self.ticket(cli.send("brief", key)), first)
        cli.send("submit", key, stdin=dict(turn=token, about=cli.about()), result=2)
        cli.send("submit", key, stdin=dict(turn=token, reviews={"E1": note}, views=views("E1")), result=2)
        cli.send("submit", key, stdin=dict(turn=first[1], reviews={"E2": note}, views=views("E2")), result=2)
        cli.send("submit", key, "--part", "E1",
                 stdin=dict(turn=first[1], reviews={"E1": note}, views=views("E1")), result=2)
        cli.send("finish", key, result=2)
        self.assertFalse((run / "done.json").exists())
        self.assertEqual(stored, {p: p.read_bytes() for p in stored})

        # Questions may sit between cards. Only the program chooses the next ID.
        seen, tokens = [], {token}
        for _ in range(len(cards) + len(questions)):
            item, turn = self.ticket(current)
            self.assertIn("J アクセシビリティ", current)
            self.assertIn("A〜J", current)
            self.assertNotIn(item, seen)
            self.assertNotIn(turn, tokens)
            if item in cards:
                self.assertIn(cards[item], current)
                for title in questions.values():
                    self.assertNotIn(title, current)
                answer = dict(turn=turn, reviews={item: note}, views=views(item))
            else:
                self.assertIn(item, questions)
                self.assertIn(questions[item], current)
                answer = dict(turn=turn, checks=[dict(note, id=item)], views=views(item))
                cli.send("submit", key, stdin=dict(answer, checks=answer["checks"] * 2), result=2)
            if item in ("E1", "問い1"):
                self.reject_incomplete(key, item, answer)
            current = cli.send("submit", key, stdin=answer)
            if item in ("E1", "問い1"):
                saved = {p: p.read_bytes() for p in stored}
                retry = cli.send("submit", key, stdin=answer)
                self.assertEqual(TURN.findall(retry), TURN.findall(current))
                self.assertEqual(saved, {p: p.read_bytes() for p in saved})
            seen.append(item)
            tokens.add(turn)
        self.assertEqual([i for i in seen if i in cards], list(cards))
        self.assertCountEqual(seen, [*cards, *questions])
        self.assertNotRegex(current, TURN)
        # Even with every step and collector answer present, finish must recheck the cells.
        work = run / "work.jsonl"
        saved = work.read_bytes()
        rows = lines(work)
        del rows[-1]["views"][seen[-1]]["J"]
        atomic(work, "".join(json.dumps(row) + "\n" for row in rows))
        cli.send("finish", key, result=2)
        self.assertFalse((run / "done.json").exists())
        work.write_bytes(saved)
        cli.send("finish", key)
        listing = json.loads(cli.send("list", key, "--json"))
        self.assertEqual(listing["change"], about["change"])
        self.assertEqual(listing["views"][0]["label"], "改修後に不具合が発生している可能性")
        self.assertCountEqual([row["id"] for row in listing["reviews"]], list(cards))
        self.assertCountEqual([row["id"] for row in listing["questions"]], list(questions))
        expected = [f"{item}/{axis}" for item in [*cards, *questions] for axis in "ABCDEFGHIJ"]
        self.assertEqual([row["id"] for row in listing["views"]], expected)
        progress = listing["viewProgress"]
        self.assertEqual(progress["axisCount"], 10)
        self.assertEqual(progress["expected"], len(expected))
        self.assertEqual(progress["recorded"], len(expected))
        self.assertEqual(progress["missing"], [])
        self.assertEqual(progress["outcomes"]["未確認"], len(expected))
        submitted = views(*seen)
        for row in listing["views"]:
            self.assertEqual(row["id"], f"{row['item']}/{row['axis']}")
            self.assertEqual(row["result"], "未確認")
            self.assertEqual(row["note"], submitted[row["item"]][row["axis"]]["note"])
            self.assertTrue(row["refs"])
            self.assertTrue(all(isinstance(ref, str) for ref in row["refs"]))
            anchors = plan["extraction"]["viewRefs"][row["item"]]
            if anchors:
                self.assertEqual(row["refs"], [anchors[0]])
        self.assertEqual(json.loads(cli.send("resume", key, "--json")), listing)


if __name__ == "__main__":
    unittest.main()
