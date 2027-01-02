"""Offline CLI checks for the evidence cursor, the parent decision and the sealed ledger."""

import json
import re
import unittest
from copy import deepcopy

import test_cli as cli
from nine_fixture import views
from prreview.core import atomic, lines, load

TARGET = re.compile(r"今回の対象 (概要|K[0-9]+|E[0-9]+|問い[0-9]+)")
TURN = re.compile(r"受付符号 ([0-9a-f]{16})")


def parent_answer(item, turn):
    note = dict(result="未確認", note="上限と温度区分の対応が仕様に書かれていない。")
    key = {"reviews": {item: note}} if item.startswith("E") else {"checks": [dict(note, id=item)]}
    return dict(turn=turn, views=views(item), **key)


def evidence_answer(packet, turn):
    rows = []
    for part in packet["items"]:
        # Keep fixture decisions explicitly unresolved.
        from prreview.evidence_steps import quote_lines
        line = max(quote_lines(part), key=len)
        rows.append(dict(id=part["id"], axis="H", result="未確認", quote=line[:48],
                         note=f"{part['id']} に対応する入力条件の契約が未確定。"))
    return dict(turn=turn, evidence=rows)


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "install the pinned optional graph runtime with scripts/install_graph.py")
class EvidenceSteps(unittest.TestCase):
    def setUp(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        (cli.REPO / "src/choices.ts").write_text("""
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
        cli.git("add", "--", "src/choices.ts")
        cli.git("commit", "-q", "-m", "temperature choices")
        self.args = ("start", "--repo", cli.REPO, "--base", "HEAD~")

    def ticket(self, page):
        labels, tokens = set(TARGET.findall(page)), set(TURN.findall(page))
        self.assertEqual(len(labels), 1, page)
        self.assertEqual(len(tokens), 1, page)
        return labels.pop(), tokens.pop()

    def begin(self):
        key, page = cli.send(*self.args, "--graph", "--evidence-steps", "--brief").split("\n", 1)
        self.run = cli.RUNS / key
        self.plan = load(self.run / "input/plan.json")
        self.packets = {x["id"]: x for x in self.plan["evidenceSteps"]}
        self.assertTrue(self.packets)
        self.assertEqual(len(self.packets), len(self.plan["evidenceSteps"]))
        self.assertEqual({p["owner"] for p in self.packets.values()},
                         set(self.plan["extraction"]["viewRefs"]))
        label, self.about_token = self.ticket(page)
        self.assertEqual(label, "概要")
        return key, cli.send("submit", key, stdin=dict(turn=self.about_token, about=cli.about()))

    def test_explicit_mode_has_a_distinct_review_and_cannot_be_bypassed_with_focus(self):
        cli.send(*self.args, "--evidence-steps", result=2)
        cli.send(*self.args, "--graph", "--evidence-steps", "--focus", result=2)
        plain = cli.send(*self.args, "--graph", "--brief").split()[0]
        self.assertNotIn("evidenceSteps", load(cli.RUNS / plain / "input/plan.json"))
        key, first = self.begin()
        self.assertNotEqual(plain, key)
        self.assertEqual(self.ticket(first)[0], "K1")
        same_key, page = cli.send(*self.args, "--graph", "--evidence-steps", "--brief").split("\n", 1)
        self.assertEqual(same_key, key)
        self.assertEqual(self.ticket(first), self.ticket(page))
        self.assertEqual(cli.send(*self.args, "--graph", "--brief").split()[0], plain)
        cli.send("focus", key, "E1", result=2)

    def records(self):
        return {k: (self.run / k).read_bytes()
                for k in ("work.jsonl", "review/chat/out.jsonl", "review/sequence.json")}

    def test_incomplete_wrong_or_foreign_evidence_cannot_advance(self):
        key, page = self.begin()
        first, turn = self.ticket(page)
        packet = self.packets[first]
        answer = evidence_answer(packet, turn)
        saved = self.records()
        cells = answer["evidence"]
        parent = parent_answer(packet["owner"], turn)
        cli.send("submit", key, "--part", "E1", stdin=answer, result=2)
        cli.send("submit", key, "--finish", stdin=answer, result=2)
        cli.send("finish", key, result=2)
        self.assertFalse((self.run / "done.json").exists())
        invalid = {
            "skip": parent,
            "mixed": {**parent, **answer},
            "old turn": dict(answer, turn=self.about_token),
            "missing": dict(answer, evidence=cells[:-1]),
            "duplicate": dict(answer, evidence=cells + cells[:1]),
        }
        for field, val in (("id", "K9999.1"), ("result", "OK"), ("quote", "not-in-this-source"),
                           ("quote", cells[0]["quote"][:2]), ("note", "問題なし"), ("axis", "K"),
                           ("note", cells[0]["quote"])):
            bad = dict(cells[0], **{field: val})
            invalid[field, val] = dict(answer, evidence=[bad, *cells[1:]])
        for reason, invalid_answer in invalid.items():
            with self.subTest(reason=reason):
                cli.send("submit", key, stdin=invalid_answer, result=2)
        self.assertEqual(self.records(), saved)
        self.assertEqual(self.ticket(cli.send("resume", key)), (first, turn))

    def test_concern_must_reach_the_corresponding_axis_and_have_a_topic(self):
        key, page = self.begin()
        for packet in self.packets.values():
            if packet["owner"] != "E1":
                continue
            label, turn = self.ticket(page)
            self.assertEqual(label, packet["id"])
            answer = evidence_answer(packet, turn)
            if label == "K1":
                answer["evidence"][0].update(
                    axis="F", result="論点", note="同じ温度区分を二か所で判定している。")
            page = cli.send("submit", key, stdin=answer)
        item, turn = self.ticket(page)
        self.assertEqual(item, "E1")
        parent = parent_answer(item, turn)
        saved = self.records()
        # A regular all-unknown answer has all ten fields but drops this concern.
        cli.send("submit", key, stdin=parent, result=2)
        self.assertEqual(self.records(), saved)
        decision = dict(result="論点", note="温度の区分を変えるたびに二か所を直す必要がある。", topics=["相談1"])
        parent["views"][item]["F"].update(decision)
        parent["reviews"][item].update(decision)
        parent["consultations"] = {"相談1": "温度の区分の判定を共通化できますか。"}
        cli.send("submit", key, stdin=parent)
        self.assertIn("相談1", lines(self.run / "work.jsonl")[-1]["consultations"])

    def test_order_replay_parent_handoff_and_integrity(self):
        key, page = self.begin()
        cards = self.plan["extraction"]["cards"]
        questions = [f"問い{i+1}" for i in range(len(self.plan["questions"]))]
        self.assertTrue(questions)
        order = []
        for owner in [cards[0]["id"], *questions]:
            order.extend(k for k, row in self.packets.items() if row["owner"] == owner)
            order.append(owner)
        checked_multiple = False
        for item in order:
            label, turn = self.ticket(page)
            self.assertEqual(label, item)
            if item in self.packets:
                packet = self.packets[item]
                answer = evidence_answer(packet, turn)
                rows = answer["evidence"]
                for row in rows:
                    self.assertIn(row["id"], page)
                    self.assertIn(row["quote"], page)
                if len(rows) > 1 and not checked_multiple:
                    stale = self.records()
                    cli.send("submit", key, stdin=dict(answer, evidence=list(reversed(rows))), result=2)
                    swapped = deepcopy(answer)
                    elsewhere = next(
                        cell["quote"] for p in self.packets.values()
                        for cell in evidence_answer(p, turn)["evidence"]
                        if cell["quote"] not in packet["items"][0]["body"])
                    swapped["evidence"][0]["quote"] = elsewhere
                    cli.send("submit", key, stdin=swapped, result=2)
                    repeated = deepcopy(answer)
                    repeated["evidence"][1]["note"] = rows[0]["note"]
                    cli.send("submit", key, stdin=repeated, result=2)
                    self.assertEqual(stale, self.records())
                    checked_multiple = True
            else:
                answer = parent_answer(item, turn)
                stale = self.records()
                # Other unresolved axes keep the overall verdict unchanged.
                wrong = deepcopy(answer)
                wrong["views"][item]["H"]["result"] = "懸念なし"
                cli.send("submit", key, stdin=wrong, result=2)
                self.assertEqual(stale, self.records())
            page = cli.send("submit", key, stdin=answer)
            if item == "K1":
                accepted = self.records()
                retry = cli.send("submit", key, stdin=answer)
                self.assertEqual(self.ticket(retry), self.ticket(page))
                self.assertEqual(self.ticket(cli.send("resume", key)), self.ticket(page))
                self.assertEqual(self.records(), accepted)
        self.assertTrue(checked_multiple)
        self.assertNotRegex(page, TURN)
        work = self.run / "work.jsonl"
        saved = work.read_bytes()
        events = lines(work)
        self.assertEqual([row["step"]["id"] for row in events], ["概要", *order])
        # Even when all turns are present, finish must recheck the individual answers.
        missing = deepcopy(events)
        missing[1]["evidence"].pop()
        modified = deepcopy(events)
        modified[1]["evidence"][0]["note"] = "受理後に別の説明に変えた。"
        for changed in (missing, modified, [e for e in events if e["step"]["id"] != "K1"]):
            atomic(work, "".join(json.dumps(e) + "\n" for e in changed))
            cli.send("finish", key, result=2)
            self.assertFalse((self.run / "done.json").exists())
        work.write_bytes(saved)
        cli.send("finish", key)
        listing = json.loads(cli.send("list", key, "--json"))
        self.assertEqual(listing["viewProgress"]["recorded"], 10 * (len(cards) + len(questions)))
        self.assertEqual(listing["viewProgress"]["missing"], [])
        expected = [dict(row, owner=self.packets[e["step"]["id"]]["owner"],
                         kind=part["kind"], title=part["title"])
                    for e in events if e["step"]["id"].startswith("K")
                    for row, part in zip(e["evidence"], self.packets[e["step"]["id"]]["items"], strict=True)]
        progress = listing["evidenceProgress"]
        self.assertEqual(progress["expected"], len(expected))
        self.assertEqual(progress["recorded"], len(expected))
        self.assertEqual(progress["packets"], len(self.packets))
        self.assertEqual(progress["outcomes"]["未確認"], len(expected))
        self.assertEqual([{k: v for k, v in row.items() if k in expected[0]}
                          for row in listing["evidenceSteps"]], expected)
        self.assertEqual(json.loads(cli.send("resume", key, "--json")), listing)
        work.write_bytes(saved + b"\n")
        cli.send("list", key, "--json", result=2)


if __name__ == "__main__":
    unittest.main()
