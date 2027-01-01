"""Synthetic extraction runs. Only the selected cards and machine questions need decisions."""

import json
import unittest
from unittest.mock import patch

from test_submit_finish import SubmissionFixture, cli
from prreview import axes, intake, results, sequence
from prreview.core import Problem, atomic, lines, load


class CardReceipt(SubmissionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.plan = self.run_dir / "input/plan.json"
        self.work = self.run_dir / "work.jsonl"
        plan = load(self.plan)
        plan["questions"][0]["fact"] = "repo/src/items.ts:2"
        self.cards = [
            dict(id="E1", file="src/items.ts", refs=["repo/src/items.ts:2", "before/src/items.ts:2"]),
            dict(id="E2", file="src/renamed.ts", refs=[]),
            dict(id="E3", file="src/old.ts", refs=["before/src/old.ts:1"]),
        ]
        self.coverage = dict(files=3, added=1, deleted=2, groups=800, comparisons=900,
                             references=2000, indexes=3, slices=1, gaps=4, packets=2,
                             questions=1, unassigned=1)
        plan["extraction"] = dict(cards=self.cards, coverage=self.coverage)
        atomic(self.plan, plan)
        source = self.run_dir / "source.json"
        atomic(source, dict(load(source), nfiles=3))
        self.issue = dict(result="論点", note="空の一覧でも加算される", topics=["count1"])
        self.skipped = dict(result="対象外", note="ファイル名だけの変更")
        self.unknown = dict(result="未確認", note="削除された処理の代替先が不明")
        self.reviews = dict(E1=self.issue, E2=self.skipped, E3=self.unknown)
        self.payload.pop("checked")

    def test_missing_questions_cards_and_about_block_finish(self):
        self.assertEqual(intake.current(self.run_dir)["reviews"], ["E1", "E2", "E3"])
        first = dict(checked=[], reviews=dict(E2=self.skipped))
        message = self.submit(first, result=2)
        for text in (message, cli.send("status", self.key), cli.send("resume", self.key)):
            for expected in ("問い1", "E1、E3"):
                self.assertIn(expected, text)
            for unexpected in ("P1", "8観点", "未確認の差分", "未判定の比較"):
                self.assertNotIn(unexpected, text)
        self.assertIn("about", message)
        self.assertFalse(self.done.exists())
        cli.send("finish", self.key, result=2)
        more = dict(findings=self.payload["findings"], reviews=self.reviews)
        self.assertIn("問い1", self.submit(more, result=2))
        self.assertIn("about", self.submit(dict(checks=self.payload["checks"]), result=2))
        final = dict(about=cli.about())
        self.submit(final)
        original = self.history()
        self.assertIn("確定済み", self.submit(final))
        self.assertEqual(self.history(), original)
        self.assertEqual(sum(len(r.get("reviews", {})) for r in lines(self.work)), 3)
        self.assertFalse(any(r["checked"] for r in lines(self.work)))
        self.assertTrue(intake.verify_receipt(self.run_dir))

    def test_unsealed_ledger_rechecks_all_card_ids(self):
        intake.submit(self.run_dir, dict(self.payload, reviews=self.reviews))
        self.assertTrue(intake.current(self.run_dir)["ready"])
        with self.assertRaises(Problem):
            intake.submit(self.run_dir, dict(reviews=dict(E1=self.unknown)))
        row, = lines(self.work)
        for extra in (dict(reviews=dict(E2=self.skipped)), dict(reviews=dict(E4=self.skipped)),
                      dict(checked=["P1"]), dict(axes={}), dict(comparisons={})):
            atomic(self.work, json.dumps(row) + "\n" + json.dumps(extra) + "\n")
            with self.subTest(extra=extra), self.assertRaises(Problem):
                intake.finish(self.run_dir)
        del row["reviews"]["E3"]
        atomic(self.work, json.dumps(row) + "\n")
        self.assertEqual(intake.current(self.run_dir)["reviews"], ["E3"])
        with self.assertRaises(Problem):
            intake.finish(self.run_dir)
        self.assertFalse(self.done.exists())

    def test_missing_graph_blocks_reading_and_writing(self):
        intake.submit(self.run_dir, dict(self.payload, reviews=self.reviews))
        atomic(self.plan, dict(load(self.plan), graph={}))
        original = self.history()
        for operation in (intake.current, intake.finish, lambda run: intake.submit(run, self.payload)):
            with self.subTest(operation=operation), self.assertRaisesRegex(Problem, "解析グラフ"):
                operation(self.run_dir)
        self.assertEqual(self.history(), original)

    def test_consultation_alone_does_not_create_a_candidate(self):
        reviews = dict(self.reviews, E1=dict(self.issue, topics=["相談1"]))
        self.submit(dict(about=cli.about(), reviews=reviews, consultations={"相談1": "加算は必要ですか？"},
                         checks=[dict(id="問い1", result="未確認", note="入力の前提が不明")]))
        data = results.build(self.run_dir)
        self.assertEqual(data["counts"]["candidates"], 0)
        self.assertEqual(data["consultations"][0]["sources"], ["E1"])
        self.assertEqual(data["reviews"][0]["targets"], ["相談1"])

    def test_consultations_aliases_reasons_and_coverage_survive_resume(self):
        issue = dict(self.issue, topics=["alias", "count1", "相談1"])
        other = dict(result="論点", note="同じ件数を加工している", topics=["相談1"])
        first = dict(self.payload, findings=[cli.finding(), cli.finding(key="alias")],
                     reviews=dict(E1=issue), consultations={"相談1": "件数を集計する場所を統一しますか？"})
        self.submit(first, result=2)
        self.submit(dict(reviews=dict(E2=other, E3=self.unknown)))
        data = json.loads(cli.send("list", self.key, "--json"))
        self.assertEqual(data, json.loads(cli.send("resume", self.key, "--json")))
        self.assertEqual(data["extraction"], dict(coverage=self.coverage, counts={"論点": 2, "未確認": 1}))
        self.assertEqual(data["counts"]["candidates"], 1)
        self.assertEqual(data["counts"]["omitted"], 1)
        self.assertEqual(data["consultations"][0]["sources"], ["E1", "E2"])
        self.assertEqual(data["reviews"][0]["targets"], ["chat-1", "相談1"])
        self.assertEqual([r["refs"] for r in data["reviews"]], [c["refs"] for c in self.cards])
        self.assertNotIn("impact", data)
        text = cli.send("list", self.key)
        self.assertEqual(text, cli.send("resume", self.key))
        for phrase in ("カード・未確認", self.unknown["note"], other["note"], "E1", "E2", "E3",
                       first["consultations"]["相談1"], "ledger", "掲載漏れ 0件"):
            self.assertIn(phrase, text)
        rows = lines(self.work)
        del rows[0]["reviews"]["E1"]
        atomic(self.work, "".join(json.dumps(r) + "\n" for r in rows))
        with self.assertRaises(Problem):
            results.build(self.run_dir)

    def test_worker_retries_and_duplicate_finding_keys(self):
        part = dict(findings=self.payload["findings"], checks=self.payload["checks"],
                    reviews=dict(E1=self.issue))
        cli.send("submit", self.key, "--part", "E1", stdin=part)
        original = self.history()
        cli.send("submit", self.key, "--part", "E1", stdin=part)
        cli.send("submit", self.key, "--part", "E1", stdin=dict(part, reviews=dict(E1=self.skipped)), result=2)
        self.assertEqual(self.history(), original)
        other = dict(findings=part["findings"], reviews=dict(E2=self.issue))
        cli.send("submit", self.key, "--part", "E2", stdin=other)
        self.submit(dict(about=cli.about(), reviews=dict(E3=self.unknown)))
        data = results.build(self.run_dir)
        self.assertEqual(data["aliases"][0]["key"], "E2-count1")
        self.assertEqual(data["questions"][0]["findings"], ["chat-1"])
        self.assertEqual([r["targets"] for r in data["reviews"]], [["chat-1"], ["chat-1"], []])

    def test_bad_batches_cannot_claim_cards(self):
        invalid = [dict(checked=["P1"]), dict(axes={}), dict(comparisons={}), dict(turn="unexpected"),
                   dict(reviews={}), dict(reviews=dict(E4=self.skipped)),
                   dict(consultations={"相談1": "この処理は共通化できますか？"})]
        for cell in (dict(self.issue, topics=["unknown"]), dict(self.issue, topics=["相談1"]),
                     dict(self.issue, topics=[]), dict(self.issue, refs=[1]), dict(self.skipped, note="問題なし"),
                     dict(self.unknown, topics=["count1"]), dict(self.skipped, result="確認済み")):
            invalid.append(dict(reviews=dict(E1=cell)))
        for case in invalid:
            with self.subTest(case=case), self.assertRaises(Problem):
                intake.submit(self.run_dir, dict(self.payload, reviews=self.reviews) | case)
        self.assertFalse(self.work.exists())
        self.assertFalse(self.events.exists())
        with self.assertRaises(Problem):
            axes.collect({}, [], set(), set(), dict(reviews=dict(E1=self.unknown)))
        message = self.submit(dict(self.payload, reviews=self.reviews,
                                   findings=[cli.finding(size="不正")]), result=2)
        self.assertIn(intake.RETRY_REVIEWS, message)
        self.assertNotIn("checked", message)
        self.assertEqual(intake.current(self.run_dir)["reviews"], ["E1", "E2", "E3"])
        self.submit(dict(self.payload, reviews=self.reviews))
        self.assertEqual(len(results.build(self.run_dir)["omitted"]), 1)


class OrderedIntake(SubmissionFixture, unittest.TestCase):
    """Isolate the commit point from pagination while using the real local collector."""

    def setUp(self):
        super().setUp()
        self.work = self.run_dir / "work.jsonl"
        self.delivery = self.run_dir / "review/sequence.json"
        path = self.run_dir / "input/plan.json"
        extraction = dict(delivery="ordered", coverage=dict(files=1),
                          cards=[dict(id="E1", file="src/items.ts", refs=["repo/src/items.ts:2"], questions=[1])])
        self.plan = dict(load(path), extraction=extraction)
        atomic(path, self.plan)
        intake.submit(self.run_dir, dict(turn=self.issue(), about=cli.about()))
        self.card = dict(turn=self.issue(), reviews=dict(E1=dict(result="未確認", note="利用先の仕様が不明")))

    def issue(self):
        with (patch.object(sequence.graph, "check_plan"),
              patch.object(sequence, "_body", return_value="確認する資料")):
            sequence.present(self.run_dir, self.plan)
        return load(self.delivery)[-1]["turn"]

    def question(self):
        return dict(turn=self.issue(), checks=[dict(id="問い1", result="未確認", note="入力の資料が不足")])

    def test_rejections_must_be_corrected_on_the_same_step(self):
        bad = dict(self.card, findings=[cli.finding(key="form", refs=[]), cli.finding(key="store", size="不正")],
                   omitted=self.payload["omitted"])
        self.assertIn(intake.RETRY_STEP, intake.submit(self.run_dir, bad)[1])
        _, errors = intake.submit(self.run_dir, self.card)
        for key in ("form", "store"):
            self.assertIn(key, " ".join(errors))
        self.assertEqual(intake.current(self.run_dir)["stepPending"], "E1")
        self.assertNotIn("step", lines(self.work)[1])
        corrected = dict(self.card, findings=[cli.finding(key="form"), cli.finding(key="store")])
        self.assertEqual(intake.submit(self.run_dir, corrected)[1], [])
        self.assertEqual(intake.current(self.run_dir)["stepPending"], "問い1")
        intake.submit_and_finish(self.run_dir, self.question())
        self.assertEqual(len(results.build(self.run_dir)["omitted"]), 1)

    def test_interrupted_after_check_cannot_finish_without_step(self):
        answer = dict(self.card, findings=[cli.finding(key=1)])
        expected = intake.fingerprint(answer)
        intake.submit(self.run_dir, answer)
        self.assertEqual(answer["findings"][0]["key"], 1)
        self.assertEqual(lines(self.work)[-1]["payload"], expected)
        self.assertEqual(lines(self.work)[-1]["step"]["payload"], expected)
        answer_again = dict(reversed(answer.items()))
        original = self.history()
        self.assertEqual(intake.submit(self.run_dir, answer_again)[1], [])
        self.assertEqual(self.history(), original)
        question = self.question()
        write = intake.log

        def interrupt(path, row):
            if path == self.work:
                raise OSError("interrupted")
            write(path, row)

        with patch.object(intake, "log", side_effect=interrupt), self.assertRaises(OSError):
            intake.submit(self.run_dir, question)
        state = intake.current(self.run_dir)
        self.assertEqual(state["questions"], [])
        self.assertEqual(state["stepPending"], "問い1")
        self.assertFalse(state["ready"])
        with self.assertRaises(Problem):
            intake.finish(self.run_dir)
        intake.submit(self.run_dir, question)
        intake.finish(self.run_dir)
        self.assertEqual([row["step"]["id"] for row in lines(self.work)], ["概要", "E1", "問い1"])
        self.assertTrue(intake.verify_receipt(self.run_dir))
        atomic(self.delivery, {})
        with self.assertRaises(Problem):
            intake.verify_receipt(self.run_dir)


if __name__ == "__main__":
    unittest.main()
