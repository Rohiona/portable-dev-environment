"""Local usage accounting in disposable reviews. No live models or session logs."""

import json
import shutil
import unittest

import test_cli as t
from prreview.core import load


class Usage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        start = t.send(
            "start", "--repo", t.REPO, "--base", "HEAD~", "--new", "--brief",
            "--title", "集計", "--description", "空の一覧は0件。",
        )
        key, cls.initial = start.split("\n", 1)
        cls.frozen = t.RUNS / key

    def setUp(self):
        self.key = self._testMethodName
        self.path = t.RUNS / self.key
        shutil.copytree(self.frozen, self.path)

    def report(self, *args):
        return json.loads(t.send("usage", self.key, *args))

    def submit(self):
        plan = load(self.path / "input/plan.json")
        t.send("submit", self.key, "--finish", stdin=dict(
            about=t.about(),
            checked=[p["id"] for p in plan["packets"]],
            checks=[dict(id=f"問い{i + 1}", result="未確認", note="調査中。")
                    for i in range(len(plan["questions"]))],
            findings=[t.finding(), t.finding(key="second", title="別の確認")],
        ))

    def test_known_phase_totals_are_cumulative(self):
        before = self.report()
        for counts in before["tokens"].values():
            self.assertEqual(counts, dict(input=None, output=None, total=None))
        traffic = before["traffic"]
        self.assertTrue(traffic["from_start"])
        self.assertEqual(traffic["materials"], dict(calls=1, chars=len(self.initial)))
        again = t.send("brief", self.key)
        first = self.report("--materials", "80/20", "--scripts", "30")
        self.assertEqual(first["traffic"]["materials"]["chars"], len(self.initial) + len(again))
        self.assertIsNone(first["tokens"]["all"]["total"])
        partial = self.report("--other", "0/0")["tokens"]
        self.assertEqual(partial["all"], dict(input=None, output=None, total=130))
        full = self.report("--scripts", "18/12")["tokens"]
        self.assertEqual(full["all"], dict(input=98, output=32, total=130))
        self.assertEqual(self.report("--scripts", "30")["tokens"], full)
        for invalid in ("-2", "1/-1", "1/2/3", "1.5", "10/25", "19/10", "29"):
            t.send("usage", self.key, "--other", "5", "--scripts", invalid, result=2)
        self.assertEqual(self.report()["tokens"], full)

    def test_budget_and_usage_share_one_verification_counter(self):
        self.report("--materials", "50000")
        self.assertNotIn("ここで報告", t.send("budget", self.key, "start"))
        self.report("--scripts", "27000/3000")
        self.assertIn("ここで報告", t.send("budget", self.key))
        t.send("budget", self.key, "--tokens", "29999", result=2)
        t.send("budget", self.key, "--tokens", "31000")
        self.assertEqual(self.report()["tokens"]["scripts"], dict(input=None, output=None, total=31000))
        t.send("budget", self.key, "pause", "一度止める")
        self.assertEqual(self.report("--other", "0")["tokens"]["all"]["total"], 81000)
        self.assertIn("中断中", t.send("budget", self.key))
        t.send("probe", self.key, "chat-1", stdin={}, result=2)
        self.assertEqual(self.report()["traffic"]["plans"], {})

    def test_provider_total_is_one_snapshot_with_no_inferred_phase(self):
        self.assertFalse(self.report()["provider_total"])
        total = self.report("--total", "120")
        self.assertTrue(total["provider_total"])
        self.assertEqual(total["tokens"]["all"], dict(input=None, output=None, total=120))
        partial = self.report("--total", "90/30", "--materials", "80/20", "--other", "0/0")
        self.assertEqual(partial["tokens"]["scripts"], dict(input=None, output=None, total=None))
        self.assertEqual(partial["tokens"]["all"], dict(input=90, output=30, total=120))
        for invalid in ("15/5", "5/15", "1", "21"):
            t.send("usage", self.key, "--scripts", invalid, result=2)
        self.assertEqual(self.report(), partial)
        self.report("--scripts", "20")
        t.send("budget", self.key, "--tokens", "30", result=2)
        full = self.report("--total", "110/40", "--scripts", "30/20")
        self.assertEqual(full["tokens"]["all"], dict(input=110, output=40, total=150))
        self.assertIn("50トークン", t.send("budget", self.key))

    def test_partial_direction_cannot_exceed_provider_total(self):
        self.report("--total", "70/30")
        for invalid in ("80/0", "0/40", "101"):
            t.send("usage", self.key, "--materials", invalid, result=2)
        self.assertIsNone(self.report()["tokens"]["materials"]["total"])

    def test_rewrites_rejections_replays_and_current_unknowns(self):
        self.submit()
        self.assertEqual(self.report()["verification"]["pending_count"], 2)
        blocked = dict(blocked="端末が不足", setup="端末を準備する")
        t.send("probe", self.key, "chat-1", stdin="bad json", result=2)
        t.send("probe", self.key, "chat-1", stdin=dict(blocked="bad input"), result=2)
        t.send("probe", self.key, "chat-1", stdin=blocked)
        t.send("probe", self.key, "chat-1", stdin=dict(reversed(list(blocked.items()))))
        first = self.report()
        counts = first["traffic"]["plans"]["probe"]
        self.assertEqual(counts["calls"], 4)
        self.assertEqual(counts["rejected"], 2)
        self.assertEqual(counts["unreadable"], 1)
        self.assertEqual(counts["revisions"], 1)
        self.assertEqual(first["verification"]["unconfirmed_count"], 1)
        self.assertIn("端末を準備", first["verification"]["unconfirmed"][0]["reason"])
        self.assertEqual(first["verification"]["pending"], ["chat-2"])
        self.assertNotIn("端末", (self.path / "usage.json").read_text())
        self.assertNotIn("bad input", (self.path / "usage.json").read_text())
        t.confirm(self.key)
        t.send("probe", self.key, "chat-1", "--replay")
        current = self.report()
        counts = current["traffic"]["plans"]["probe"]
        self.assertEqual(counts["calls"], 5)
        self.assertEqual(counts["revisions"], 2)
        self.assertEqual(current["verification"]["accepted_revisions"], 1)
        self.assertEqual(current["verification"]["probes"], 4)
        self.assertEqual(current["verification"]["unconfirmed"], [])
        self.assertEqual(current["verification"]["unconfirmed_count"], 0)
        self.assertEqual(current["verification"]["pending_count"], 1)

    def test_amendment_cannot_reuse_old_reasons_or_plan(self):
        self.submit()
        t.send("probe", self.key, "chat-1", stdin=dict(blocked="実機が必要", setup="手配する"))
        t.send("amend", self.key, "chat-1", "--reason", "対象を確認", stdin=dict(when="全員が対象"))
        current = self.report()["verification"]
        self.assertEqual(current["unconfirmed"], [])
        self.assertEqual(current["pending_count"], 2)
        t.send("probe", self.key, "chat-1", stdin=dict(blocked="再調査が必要", setup="入力を確認"))
        after = self.report()
        self.assertEqual(after["traffic"]["plans"]["probe"]["revisions"], 0)
        self.assertNotIn("実機が必要", str(after["verification"]))
        self.assertIn("再調査が必要", str(after["verification"]))

    def test_legacy_missing_data_and_preview(self):
        (self.path / "usage.json").unlink()
        t.send("budget", self.key, "--tokens", "20")
        path = self.path / "budget.json"
        state = load(path)
        state.pop("usage")
        path.write_text(json.dumps(state))
        data = self.report()
        self.assertEqual(data["tokens"]["scripts"]["total"], 20)
        self.assertIsNone(data["tokens"]["all"]["total"])
        self.assertFalse(data["traffic"]["from_start"])
        t.send("ui-preview", self.key, stdin={"bad": True}, result=2)
        self.assertEqual(self.report()["traffic"]["plans"]["ui-preview"]["rejected"], 1)
        self.assertFalse((self.path / "verification.jsonl").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
