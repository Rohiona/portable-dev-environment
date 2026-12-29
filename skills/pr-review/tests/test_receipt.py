"""Exercise loss detection and correction against isolated, synthetic local records."""

import json
import unittest

from test_submit_finish import SubmissionFixture, cli
from prreview import evidence, intake
from prreview.core import Problem, atomic, digest, lines, load, validated_board


class Receipt(SubmissionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.info = self.run_dir / "source.json"
        self.work = self.run_dir / "work.jsonl"
        atomic(self.info, dict(load(self.info), tool_version="1.15.0"))

    def test_new_omissions_require_a_reason_but_allow_empty_evidence(self):
        memo, = self.payload["omitted"]
        for invalid in (memo["title"], dict(memo, note="なし"), dict(memo, note=" "),
                        dict(memo, refs=None), dict(memo, refs=["repo/src/items.ts:90"])):
            with self.subTest(invalid=invalid), self.assertRaises(Problem):
                intake.validate_omissions(self.run_dir, [invalid])
        second = dict(memo, refs=["repo/src/items.ts:2"])
        mixed = dict(self.payload, omitted=[memo, "理由なし", second])
        for _ in range(2):
            self.assertTrue(intake.submit(self.run_dir, mixed)[1])
        self.assertEqual(intake.current(self.run_dir)["remaining"], ["P1", "P2"])
        with self.assertRaisesRegex(Problem, "理由なし"):
            intake.submit_and_finish(self.run_dir, self.payload)
        fixed = dict(memo, title="理由なし")
        intake.submit_and_finish(self.run_dir, dict(omitted=[fixed]))
        self.assertEqual(intake.current(self.run_dir)["omitted"], [memo, second, fixed])
        self.assertTrue(intake.verify_receipt(self.run_dir))

    def test_removed_or_modified_records_never_look_like_an_empty_review(self):
        self.payload["findings"].append(cli.finding(key="copy"))
        intake.submit_and_finish(self.run_dir, self.payload)
        self.assertTrue(intake.verify_receipt(self.run_dir))
        data = self.events.read_text().splitlines(keepends=True)
        for kind in ("finding", "alias", "check"):
            with self.subTest(kind=kind):
                remaining = [x for x in data if json.loads(x)["t"] != kind]
                self.assertEqual(len(data) - len(remaining), 1)
                atomic(self.events, "".join(remaining))
                with self.assertRaises(Problem):
                    intake.verify_receipt(self.run_dir)
        atomic(self.events, "".join(data))
        original = self.work.read_bytes()
        row, = lines(self.work)
        for omissions in ([], [dict(row["omitted"][0], note="異なる理由")]):
            atomic(self.work, json.dumps(dict(row, omitted=omissions)) + "\n")
            with self.assertRaises(Problem):
                intake.verify_receipt(self.run_dir)
        self.work.unlink()
        with self.assertRaises(Problem):
            intake.verify_receipt(self.run_dir)
        self.work.write_bytes(original)
        self.assertTrue(intake.verify_receipt(self.run_dir))

    def test_receipt_required_for_new_runs_even_with_zero_candidates(self):
        check = dict(id="問い1", result="未確認", note="表示場所を確認する")
        intake.submit_and_finish(self.run_dir, dict(self.payload, findings=[], checks=[check], omitted=[]))
        self.assertTrue(intake.verify_receipt(self.run_dir))
        record = load(self.done)
        del record["receipt"]
        atomic(self.done, record)
        for version in ("1.15.0", "1.16.0", "2.0.0"):
            atomic(self.info, dict(load(self.info), tool_version=version))
            with self.assertRaises(Problem):
                intake.verify_receipt(self.run_dir)
        self.done.unlink()
        with self.assertRaises(Problem):
            intake.verify_receipt(self.run_dir)

    def test_amendment_updates_only_the_event_digest_and_cannot_reseal_damage(self):
        intake.submit_and_finish(self.run_dir, self.payload)
        original = self.events.read_bytes()
        record = load(self.done)
        intake.amend(self.run_dir, "chat-1", "再確認", {"brief": "別の条件で起こる"})
        self.assertTrue(intake.verify_receipt(self.run_dir))
        new = load(self.done)
        path = "review/chat/out.jsonl"
        self.assertNotEqual(new["receipt"].pop(path), record["receipt"].pop(path))
        self.assertEqual(new, record)
        self.events.write_bytes(original)
        with self.assertRaises(Problem):
            intake.amend(self.run_dir, "chat-1", "再確認", {"brief": "再度確認した"})
        with self.assertRaises(Problem):
            intake.submit_and_finish(self.run_dir, self.payload)
        with self.assertRaises(Problem):
            intake.finish(self.run_dir)
        self.assertEqual(self.events.read_bytes(), original)

    def test_verification_replay_is_independent_of_submission_history(self):
        tree = self.run_dir / "input/tree-id.json"
        atomic(tree, {})
        atomic(self.info, dict(load(self.info), verification=1,
                               artifacts={tree.name: digest(tree.read_bytes())},
                               description_sha256=digest((tree.parent / "desc.md").read_bytes())))
        self.payload["findings"] = [cli.finding(refs=["desc.md:1"], touch=["desc.md:1"],
                                                size="コードは変えない")]
        intake.submit_and_finish(self.run_dir, self.payload)
        board = validated_board(self.run_dir)
        evidence.record(self.run_dir, board, "chat-1", dict(fact="説明に条件がない", basis="desc.md:1"))
        evidence.record(self.run_dir, board, "chat-1", replay=True)
        self.assertEqual(len(lines(self.run_dir / "verification.jsonl")), 2)
        self.assertTrue(intake.verify_receipt(self.run_dir))

    def test_old_titles_can_still_be_restored(self):
        intake.submit_and_finish(self.run_dir, self.payload)
        atomic(self.info, dict(load(self.info), tool_version="1.14.0"))
        done = load(self.done)
        del done["receipt"]
        atomic(self.done, done)
        row, = lines(self.work)
        atomic(self.work, json.dumps(dict(row, omitted=["配色の好み"])) + "\n")
        self.assertFalse(intake.verify_receipt(self.run_dir))
        self.assertEqual(intake.current(self.run_dir)["omitted"], ["配色の好み"])
        candidate = cli.finding(title="別の条件")
        del candidate["key"]
        intake.amend(self.run_dir, "T1", "条件が判明", candidate)
        self.assertEqual(intake.current(self.run_dir)["restored"], ["T1"])
        self.assertFalse(intake.verify_receipt(self.run_dir))

    def test_unfocused_question_can_be_restored_without_shadowing_an_alias(self):
        alias = "restored-question-1"
        self.payload["findings"].append(cli.finding(key=alias))
        self.payload["checks"] = [dict(id="問い1", result="反例なし", note="表示条件が異なる",
                                       refs=["repo/src/items.ts:2"])]
        intake.submit_and_finish(self.run_dir, self.payload)
        candidate = cli.finding(title="別の条件")
        del candidate["key"]
        intake.amend(self.run_dir, "問い1", "条件が判明", candidate)
        self.assertTrue(intake.verify_receipt(self.run_dir))
        mapping = intake.registered(lines(self.events))
        self.assertEqual(mapping[alias]["id"], "chat-1")
        self.assertEqual(len({e["id"] for e in mapping.values()}), 2)
        with self.assertRaises(Problem):
            intake.amend(self.run_dir, "問い1", "再送", candidate)

    def test_linked_question_keeps_the_existing_finding(self):
        self.payload["checks"][0].update(result="未確認", note="表示条件を要確認")
        intake.submit_and_finish(self.run_dir, self.payload)
        candidate = cli.finding(title="別の条件")
        del candidate["key"]
        with self.assertRaises(Problem):
            intake.amend(self.run_dir, "問い1", "再確認", candidate)

    def test_unrelated_retry_does_not_clear_rejected_keys_or_questions(self):
        intake.submit(self.run_dir, self.payload)
        bad = dict(findings=[cli.finding(key="copy", refs=[])],
                   checks=[dict(id="問い1", result="反例なし", note="なし")])
        self.assertTrue(intake.submit(self.run_dir, bad)[1])
        with self.assertRaisesRegex(Problem, "copy"):
            intake.submit_and_finish(self.run_dir, dict(checked=["P1"]))
        with self.assertRaisesRegex(Problem, "問い1"):
            intake.submit_and_finish(self.run_dir, dict(findings=[cli.finding(key="copy")]))
        intake.submit_and_finish(self.run_dir, dict(checks=self.payload["checks"]))
        self.assertTrue(intake.verify_receipt(self.run_dir))

    def test_rejected_replacement_and_alias_can_retry_the_original(self):
        intake.submit(self.run_dir, self.payload)
        bad = [cli.finding(size="不正", replace=True), cli.finding(key="copy", size="不正")]
        self.assertTrue(intake.submit(self.run_dir, dict(findings=bad))[1])
        retry = dict(findings=[cli.finding(), cli.finding(key="copy")])
        self.assertFalse(intake.submit(self.run_dir, retry)[1])
        self.assertTrue(intake.current(self.run_dir)["ready"])
        # Omitting an optional value must not create a second body for the same alias.
        changed = cli.finding(key="copy")
        del changed["harm"]
        self.assertTrue(intake.submit(self.run_dir, dict(findings=[changed]))[1])
        intake.submit_and_finish(self.run_dir, retry)
        self.assertEqual(list(validated_board(self.run_dir)["X"]), ["chat-1"])
        original, alias = intake.registered(lines(self.events)).values()
        self.assertEqual(original["id"], alias["id"])

    def test_correction_refused_for_an_alias_can_use_the_original_key(self):
        self.payload["findings"].append(cli.finding(key="copy"))
        intake.submit(self.run_dir, self.payload)
        correction = cli.finding(key="copy", replace=True, brief="再度確認した")
        _, errors = intake.submit(self.run_dir, dict(findings=[correction]))
        self.assertIn("count1", errors[0])
        correction["key"] = "count1"
        intake.submit_and_finish(self.run_dir, dict(findings=[correction]))
        self.assertEqual(intake.registered(lines(self.events))["copy"]["body"]["brief"], "再度確認した")


if __name__ == "__main__":
    unittest.main(verbosity=2)
