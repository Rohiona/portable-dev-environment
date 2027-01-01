"""Synthetic requests only. Exercise the stdio boundary and the actual read CLI."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ROOT))
import trial_mcp as mcp


def request(method, **params):
    return dict(jsonrpc="2.0", method=method, params=params, id=1)


def call(action, args=None, **extra):
    return request("tools/call", name="review", arguments=dict(action=action, args=args or [], **extra))


class TrialMCP(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.run = self.folder / "test"
        (self.run / "review").mkdir(parents=True)
        (self.run / "source.json").write_text("{}")
        (self.run / "input").mkdir()
        (self.run / "input/desc.md").write_text("only this review")

    def stream(self, *messages, run="test"):
        data = "".join((json.dumps(x) if isinstance(x,dict) else x) + "\n" for x in messages)
        return subprocess.run(
            [sys.executable, "-I", "-B", ROOT/"trial_mcp.py", run], cwd=self.folder,
            env=dict(os.environ, PR_REVIEW_RUNS=str(self.folder)), input=data,
            capture_output=True, text=True, timeout=15,
        )

    def test_stdio(self):
        proc = self.stream(
            request("initialize", protocolVersion="2025-03-26"),
            dict(jsonrpc="2.0", method="notifications/initialized"),
            request("tools/list"), call("read",["desc.md:1"]), call("budget",["start"]),
            call("budget",["continue","yes"]), call("budget",["end"]),
            request("tools/call",name="other",arguments={}),
            '{"id":1,"method":"ping","method":"tools/list"}',
        )
        self.assertEqual(proc.returncode,0,proc.stderr)
        init, listing, read, start, nope, end, wrong, bad = map(json.loads, proc.stdout.splitlines())
        self.assertEqual(init["result"]["protocolVersion"],"2025-03-26")
        self.assertEqual([t["name"] for t in listing["result"]["tools"]],["review"])
        self.assertIn("only this review",read["result"]["content"][0]["text"])
        self.assertFalse(start["result"]["isError"])
        self.assertTrue(nope["result"]["isError"])
        self.assertFalse(end["result"]["isError"])
        self.assertEqual(json.loads((self.run/"budget.json").read_text())["responses"],[])
        self.assertIn("error",wrong)
        self.assertIn("error",bad)

    def test_bound_run(self):
        for run in ("../other", "--help", "other"):
            output = self.stream(call("format"), run=run)
            self.assertEqual(output.returncode,2)
            self.assertEqual(output.stdout,"")

    def test_manual_is_limited_to_review_references(self):
        with patch.object(mcp.subprocess, "run") as child:
            for topic in ("verification", "screen", "structure", "submit", "regression"):
                answer = mcp.reply(self.run,call("manual",[topic]))
                doc = ROOT.parent / "references" / (topic+".md")
                self.assertEqual(answer["content"][0]["text"],doc.read_text())
            for args in ([], ["setup"], ["improvement"], [".."], ["../SKILL"], ["screen.md"], ["screen","submit"]):
                self.assertTrue(mcp.reply(self.run,call("manual",args))["isError"])
            self.assertTrue(mcp.reply(self.run,call("manual",["screen"],payload={}))["isError"])
            child.assert_not_called()

    def test_unavailable_actions_and_flags_are_not_spawned(self):
        rejected = [
            call("probe",["chat-1","--jest-repo","."],payload={}),
            call("tests",["chat-1","--jest-repo","."]),
            call("ui-preview",["--item","chat-1","--jest-repo","."],payload={}),
            call("ui-preview",["--item","not-an-item"],payload={}),
            call("ui-preview",["--item","chat-1","--item","chat-2"],payload={}),
            call("ui-preview",["--full","--item=chat-1"],payload={}),
            call("probe",["chat-1","--jest-repo=other"],payload={}),
            call("probe",["chat-1","--jest"],payload={}),
            call("context",["I01/../other"]),call("context",["R"]),call("context",["V1x"]),
            call("start"),call("history"),call("usage"),call("answer"),call("resume"),
            call("next"),call("draft"),call("mark"),call("reopen"),call("verify"),
            call("budget",["pause","stop"]),call("budget",["status","--tokens","1"]),
            call("budget",["resume"]),call("budget",["end","extra"]),
            call("status",["other"]),call("status",["-h"]),call("brief",["--pa","1"]),
            call("brief",["--page=2"]),call("brief",["--page","1","--page","2"]),
            call("submit",["--part","P1"],payload={}),call("submit",["--fin"],payload={}),
            call("submit",payload="invalid"),call("amend",["chat-1","--reason","--help"],payload={}),
            call("probe",["chat-1","--replay"],payload={}),call("probe",["chat-1"]),
            call("batch",["--reuse","x"]),call("read",["../../x:2"]),
            call("format",run="other"),call("budget",["start"],payload={}),
        ]
        with patch.object(mcp.subprocess, "run") as child:
            for row in rejected:
                with self.subTest(row=row):
                    self.assertTrue(mcp.reply(self.run, row)["isError"])
            child.assert_not_called()

    def test_narrow_argv_and_input(self):
        response = subprocess.CompletedProcess([], 0, "content\n","progress\n")
        with patch.object(mcp.subprocess,"run",return_value=response) as child:
            for row in (
                call("brief",["--page","1","--budget","12000"]),
                call("related",["P1","--index"]),call("context",["dry"]),
                call("context",["extract"]),call("context",["E1"]),call("context",["ledger"]),
                call("context",["index"]),call("context",["I01","--page","2"]),
                call("context",["R100"]),call("context",["references"]),call("context",["V001"]),
                call("batch",["--reuse","a"*24,"--page","2"]),
                call("inspect",["問い1"]),call("inspect",["chat-1"]),
                call("amend",["chat-1","--reason","理由"],payload={"brief":"修正"}),
                call("ui-preview",["--full"],payload={}),call("probe",["chat-1","--replay"]),
                call("compare-dry",["D1"],payload={}),call("evidence"),call("finish"),
                call("submit",["--finish"],payload={"checked":["P1"]}),
            ):
                with self.subTest(row=row):
                    result = mcp.reply(self.run, row)
                    self.assertFalse(result["isError"])
                    self.assertEqual(result["content"][0]["text"],"content\nprogress")
                    spec = row["params"]["arguments"]
                    args, kw = child.call_args
                    self.assertEqual(args[0][4:],[spec["action"],"test",*spec["args"]])
                    self.assertEqual(kw["env"]["PR_REVIEW_RUNS"],str(self.folder))
                    self.assertEqual(json.loads(kw["input"]) if kw["input"] else None, spec.get("payload"))

    def test_only_the_host_can_bind_local_dependencies(self):
        repo = str(self.folder / "test repository")
        response = subprocess.CompletedProcess([], 0, "ok", repo)
        with patch.dict(os.environ, PR_REVIEW_JEST_REPO=repo), \
             patch.object(mcp.subprocess,"run",return_value=response) as child:
            for row in (
                call("probe",["chat-1"],payload={"jest":{"target":"src/code.ts"}}),
                call("probe",["chat-1","--replay"]),
                call("ui-preview",["--item","chat-1","--full"],payload={}),
            ):
                with self.subTest(row=row):
                    result = mcp.reply(self.run,row)
                    self.assertFalse(result["isError"])
                    self.assertNotIn(repo,result["content"][0]["text"])
                    spec = row["params"]["arguments"]
                    args,kw = child.call_args
                    self.assertEqual(args[0][4:],[spec["action"],"test",*spec["args"],"--jest-repo",repo])
                    self.assertNotIn(mcp.JEST_ENV,kw["env"])
                    self.assertNotIn(repo,kw["input"])
            mcp.reply(self.run,call("tests",["chat-1"]))
            self.assertEqual(child.call_args.args[0][4:],["tests","test","chat-1"])
            self.assertNotIn(mcp.JEST_ENV,child.call_args.kwargs["env"])
            child.reset_mock()
            self.assertTrue(mcp.reply(self.run,call("probe",["chat-1","--jest-repo","."],payload={}))["isError"])
            child.assert_not_called()
        with patch.dict(os.environ, PR_REVIEW_JEST_REPO="relative"), patch.object(mcp.subprocess,"run") as child:
            self.assertTrue(mcp.reply(self.run,call("probe",["chat-1"],payload={}))["isError"])
            child.assert_not_called()

    def test_approval_hold(self):
        def cross(*args, **kwargs):
            (self.run/"budget.json").write_text(json.dumps(dict(paused=False,elapsed=5,limit=5)))
            return subprocess.CompletedProcess([],0,"observed","approval needed")

        with patch.object(mcp.subprocess,"run",side_effect=cross) as child:
            answer = mcp.reply(self.run,call("status"))
            self.assertTrue(answer["isError"])
            self.assertIn("observed\napproval needed", answer["content"][0]["text"])
            self.assertTrue(mcp.reply(self.run,call("format"))["isError"])
            child.assert_called_once()


if __name__ == "__main__":
    unittest.main()
