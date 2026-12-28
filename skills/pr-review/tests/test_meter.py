"""Exercise provider accounting through the CLI without billing or real logs."""

from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

import test_cli as t
from test_claude_meter import assistant, result, usage
from test_codex_meter import META, START, END, FINAL, EXEC, tokens, tool


def lines(events):
    return "".join(json.dumps(event) + "\n" for event in events)


def rollout():
    return [META, START, tool(2), tool(4,"function_call_output"), tokens(5), FINAL, END]


def stream(*, partial=False):
    return [assistant("a",1,usage(2,3,4,5)), assistant("b",6,usage(1,8,0 if partial else 1,3)),
            result()]


class Meter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        cls.frozen = t.RUNS/t.start_again()

    def setUp(self):
        self.key = self._testMethodName
        self.home = t.RUNS/self.key
        shutil.copytree(self.frozen, self.home)
        self.path = self.home/"budget.json"
        self.mark()

    def mark(self, time="1970-01-01T00:00:03.320Z"):
        (self.home/"done.json").write_text(json.dumps({"time":time, "n":0}))

    def collect(self, provider, events):
        return json.loads(t.send("usage", self.key, "--collect", provider, stdin=lines(events)))

    def test_counters_follow_event_order_and_round_trip(self):
        events = rollout()
        a = self.collect("codex", events)
        self.assertEqual(a, json.loads(t.send("usage", self.key)))
        self.assertEqual(a, self.collect("codex", events))
        self.assertEqual(a["tokens"]["materials"], dict(input=40,output=20,total=60))
        self.assertEqual(a["tokens"]["scripts"], dict(input=8,output=20,total=28))
        self.assertEqual(a["tokens"]["all"], dict(input=48,output=40,total=88))
        self.assertTrue(a["provider_total"])
        m = a["measurement"]
        self.assertEqual(m["split"], "complete")
        self.assertEqual(m["cache_by_phase"], dict(materials=40,scripts=27))
        self.assertEqual((m["cache_read"],m["cache_write"],m["gross_tokens"]),(67,2,155))
        self.assertEqual(m["duration_ms"],10000)
        self.assertIsNone(m["cost_usd"])
        self.assertIn("28トークン", t.send("budget", self.key))
        saved = self.path.read_text()
        for secret in ("private-call","synthetic","ignored text"):
            self.assertNotIn(secret,saved)
        for flags in (("usage","--scripts","99"), ("budget","--tokens","28"),
                      ("usage","--collect","claude"),("usage","--collect","codex","--total","88")):
            t.send(flags[0],self.key,*flags[1:],stdin=lines(stream()),result=2)
            self.assertEqual(self.path.read_text(),saved)

    def test_input_only_exposes_no_false_output_or_zero(self):
        data = self.collect("claude", stream(partial=True))
        self.assertEqual(data["measurement"]["split"],"input_only")
        self.assertEqual(data["tokens"]["all"],dict(input=14,output=5,total=19))
        self.assertEqual(data["tokens"]["materials"],dict(input=5,output=None,total=None))
        self.assertEqual(data["tokens"]["scripts"],dict(input=9,output=None,total=None))
        self.assertEqual(data["measurement"]["cost_usd"],0.125)
        self.assertEqual(data["measurement"]["cache_write"],11)
        self.assertEqual(data["measurement"]["cache_read"],8)
        self.assertIn("不明",t.send("budget",self.key))
        self.assertNotIn("ignored text",self.path.read_text())

    def test_accepted_submit_is_the_boundary_even_after_retry(self):
        key = t.start_again()
        root = t.RUNS/key
        plan = json.loads((root/"input/plan.json").read_text())
        payload = dict(about=t.about(), checked=[p["id"] for p in plan["packets"]],
                       checks=[dict(id=f"問い{i+1}",result="未確認",note="調査中。")
                               for i in range(len(plan["questions"]))], findings=[t.finding()])
        t.send("submit",key,"--finish",stdin=payload)
        first = json.loads((root/"done.json").read_text())["time"]
        self.assertRegex(first,r"\.\d{3}\+00:00$")
        t.send("submit",key,"--finish",stdin=payload)
        self.assertEqual(json.loads((root/"done.json").read_text())["time"],first)
        t.confirm(key)
        events = stream()
        for event, offset in zip(events,(-1000,1000,2000)):
            event["timestamp"] = (datetime.fromisoformat(first)+timedelta(milliseconds=offset)).isoformat()
        data = json.loads(t.send("usage",key,"--collect","claude",stdin=lines(events)))
        self.assertEqual(data["measurement"]["split"],"complete")
        self.assertEqual(data["verification"]["probes"],1)
        self.assertEqual(data["traffic"]["plans"]["probe"]["calls"],1)

    def test_no_false_split_for_unattributed_jobs(self):
        a = self.collect("codex", EXEC)
        self.assertEqual(a["measurement"]["split"],"no_steps")
        self.assertEqual(a["tokens"]["all"]["total"],51)
        self.assertIsNone(a["measurement"]["duration_ms"])
        self.assertIsNone(a["tokens"]["scripts"]["input"])

    def test_ambiguous_legacy_timestamp(self):
        self.mark("1970-01-01T00:00:01Z")
        a = self.collect("claude",stream())
        self.assertEqual(a["measurement"]["split"],"ambiguous")
        self.assertIsNone(a["tokens"]["materials"]["total"])

    def test_reject_invalid_streams_and_mixed_jobs_without_leaks(self):
        args = ["usage",self.key,"--collect","codex"]
        for data in ("", "sensitive-placeholder", lines(rollout()[:-1]),
                     '{"type":1,"type":2}', lines(rollout())+lines(rollout())):
            self.assertNotIn("sensitive-placeholder",t.send(*args,stdin=data,result=2))
            self.assertFalse(self.path.exists())
        with patch.dict(os.environ, PR_REVIEW_USAGE_SESSION="different"):
            t.send(*args,stdin=lines(rollout()),result=2)
        self.mark("1970-01-01T00:01:00Z")
        t.send(*args,stdin=lines(rollout()),result=2)
        self.assertFalse(self.path.exists())
        self.mark()
        self.collect("codex",rollout())
        other = deepcopy(rollout())
        other[0]["payload"]["id"] = "another"
        prior = self.path.read_bytes()
        t.send(*args,stdin=lines(other),result=2)
        self.assertEqual(self.path.read_bytes(),prior)

    def test_manual_measurements_survive(self):
        t.send("usage", self.key, "--materials","4")
        prior = self.path.read_bytes()
        t.send("usage",self.key,"--collect","claude",stdin=lines(stream()),result=2)
        self.assertEqual(self.path.read_bytes(),prior)

    def test_stream_does_not_lock_review_before_completion(self):
        cmd = [str(t.ROOT/"pr-review"),"usage",self.key,"--collect","claude"]
        env = dict(os.environ, PR_REVIEW_RUNS=str(t.RUNS))
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, text=True) as proc:
            try:
                proc.stdin.write(lines(stream()[:1]))
                proc.stdin.flush()
                control = subprocess.run([cmd[0],"budget",self.key,"start"],capture_output=True,
                                         timeout=8, env=env, check=True)
                self.assertIn("計測中",control.stdout.decode())
                stdout, _ = proc.communicate(lines(stream()[1:]),timeout=8)
                self.assertEqual(proc.returncode,0)
            finally:
                if proc.poll() is None:
                    proc.kill()
        data = json.loads(stdout)
        self.assertEqual(data["measurement"]["split"],"complete")
        self.assertEqual(data["tokens"]["scripts"]["total"],10)
        self.assertEqual(data["tokens"]["materials"]["total"],9)
        self.assertIsNone(json.loads(self.path.read_text())["since"])


if __name__=="__main__":
    unittest.main()
