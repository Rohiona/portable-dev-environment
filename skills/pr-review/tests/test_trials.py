"""Offline launcher tests. The fake executable uses the real scoped MCP protocol."""

from copy import deepcopy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_cli as t
from test_meter import lines, stream
from test_codex_meter import EXEC
from prreview import preflight, trial
from prreview.core import Problem, load, stamp
import trial as host

VERSION = "3.2.1"
MODEL = "claude-sonnet-9-1"
FAKE = r"""
import datetime, json, os, subprocess, sys
if sys.argv[1:] == ["auth", "status", "--json"]:
    print(json.dumps(dict(loggedIn=True)))
    sys.exit(0)
def arg(name):
    return sys.argv[sys.argv.index(name)+1]
assert arg('--model') == 'sonnet' and arg('--output-format') == 'stream-json'
assert '--include-partial-messages' in sys.argv and '--print' in sys.argv
assert '--strict-mcp-config' in sys.argv and '--no-session-persistence' in sys.argv
assert arg('--tools') == '' and arg('--allowedTools') == 'mcp__localreview__review'
assert arg('--max-budget-usd') == '2.5' and '--effort' not in sys.argv
assert 'PR_REVIEW_JEST_REPO' not in os.environ
assert 'CLAUDE_EFFORT' not in os.environ and 'ANTHROPIC_DEFAULT_SONNET_MODEL' not in os.environ
prompt = sys.stdin.read()
assert 'brief' in prompt and 'references/improvement.md' not in prompt
def log(kind, **fields):
    print(json.dumps(dict(type=kind,session_id=arg('--session-id'),
                          timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),**fields)))
server = json.load(open(arg('--mcp-config')))['mcpServers']['localreview']
assert server['env'].get('PR_REVIEW_JEST_REPO')==trusted
assert 'manual regression' in prompt and '--item' in prompt
if trusted:
    assert trusted not in prompt
    assert '必ず Jest を先に試す' in prompt
    assert 'ローカルの依存を使う許可がない' not in prompt
else:
    assert 'ローカルの依存を使う許可がない' in prompt
def count(i, o):
    return dict(input_tokens=i, output_tokens=o, cache_read_input_tokens=2, cache_creation_input_tokens=1)
log('system',subtype='init',model=model,claude_code_version=version)
log('assistant',message=dict(id='m1',usage=count(4,6),model=model))
with subprocess.Popen([server['command'],*server['args']],text=True,stdin=subprocess.PIPE,
                      stdout=subprocess.PIPE,env={**os.environ,**server['env']}) as proc:
    def review(action,args,**kw):
        p=dict(name="review",arguments=dict(action=action,args=args,**kw))
        proc.stdin.write(json.dumps(dict(jsonrpc='2.0',method='tools/call',params=p,id=1))+'\n')
        proc.stdin.flush()
        obj=json.loads(proc.stdout.readline())
        assert obj["result"]["isError"] is False
    review('brief',[])
    review('submit',['--finish'],payload=payload)
    review('evidence',[])
    proc.stdin.close()
    assert proc.wait(timeout=5)==0
log('assistant',message=dict(id='m2',usage=count(8,12),model=model))
log('result',subtype='success',is_error=False,usage=dict(input_tokens=12, output_tokens=18,
    cache_read_input_tokens=4,cache_creation_input_tokens=2, output_tokens_details={'thinking_tokens':10}),
    modelUsage={model:dict(thinkingTokens=10)}, result='do not save responses')
"""


class Trials(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        cls.template = t.RUNS/t.start_again()

    def copy(self, key):
        run = t.RUNS/(self._testMethodName+key)
        shutil.copytree(self.template, run)
        return run

    def data(self, version=VERSION, provider="claude"):
        return dict(provider=provider, cli_version=version, latest_version=version,
                    checked_at=stamp(), status="current")

    def example(self, run, version=VERSION, model=MODEL, trusted=None):
        manifest = load(run/"input/plan.json")
        payload = dict(about=t.about(),findings=[],checked=[p["id"] for p in manifest["packets"]],
                       checks=[dict(id=f"問い{i+1}",result="未確認",note="確認待ち。")
                               for i in range(len(manifest["questions"]))])
        path = Path(t.TMP.name)/"review-test"
        path.write_text(f"#!{sys.executable}\nmodel={model!r}\nversion={version!r}\ntrusted={trusted!r}\npayload={payload!r}\n"+FAKE)
        path.chmod(0o700)
        return str(path)

    def test_launch(self):
        run = self.copy("a")
        exe = self.example(run)
        with patch.dict(os.environ, CLAUDE_EFFORT="extra", ANTHROPIC_DEFAULT_SONNET_MODEL="fixed",
                        PR_REVIEW_JEST_REPO=str(t.REPO)), \
             patch.object(preflight,"check",return_value=(exe,self.data())) as check, \
             patch("prreview.health.verify"):
            record = host.launch(run,2.5)
            with self.assertRaises(Problem):
                host.launch(run,2.5)
            check.assert_called_once_with("claude")
        self.assertIs(load(run/trial.RECEIPT)["jest_trusted"],False)
        self.assertIs(record["condition"]["jest_trusted"],False)
        self.assertEqual(record["model"],MODEL)
        self.assertEqual(record["cli_version"],VERSION)
        self.assertEqual(record["thinking_tokens"],10)
        self.assertEqual(record["condition"]["status"],"ok")
        self.assertEqual(record["split"],"complete")
        self.assertEqual(load(run/"budget.json")["measurement"]["tokens"]["all"]["total"],32)
        self.assertNotIn("do not save responses",(run/"budget.json").read_text())

    def test_trusted_trial_is_bound_before_launch_and_path_is_not_logged(self):
        run = self.copy("trusted")
        repo = str(t.REPO.resolve())
        exe = self.example(run, trusted=repo)
        args = ["trial.py","sonnet",run.name,"--max-budget-usd","2.5","--jest-repo",repo]
        with patch.object(preflight,"check",return_value=(exe,self.data())) as check, \
             patch("prreview.health.verify"), patch.object(host, "run_dir",return_value=run):
            with patch.object(sys, "argv",args), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                host.main()
            check.assert_not_called()
            output = StringIO()
            with patch.object(sys, "argv",args+["--approved"]), redirect_stdout(output):
                self.assertEqual(host.main(),0)
            check.assert_called_once_with("claude")
        self.assertEqual(json.loads(output.getvalue())["model"], MODEL)
        self.assertIs(load(run/trial.RECEIPT)["jest_trusted"],True)
        self.assertIs(json.loads(output.getvalue())["condition"]["jest_trusted"],True)
        for txt in (output.getvalue(), (run/trial.RECEIPT).read_text(), (run/"budget.json").read_text()):
            self.assertNotIn(repo,txt)

    def test_jest_trust_is_part_of_comparison(self):
        normal = self.copy("regular")
        trusted = self.copy("trusted")
        with patch("prreview.health.verify"):
            for run, repo in ((normal,None),(trusted,str(t.REPO.resolve()))):
                exe = self.example(run, trusted=repo)
                with patch.object(preflight, "check", return_value=(exe, self.data())):
                    host.launch(run,2.5,repo)
        with self.assertRaisesRegex(Problem, "合算"):
            trial.compare([normal,trusted])

    def test_unrelated_root_and_non_root_are_rejected_before_provider(self):
        run = self.copy("mismatch")
        other = Path(t.TMP.name)/"empty-repo"
        subprocess.run(["git","init","-q",str(other)],check=True)
        with patch.object(preflight,"check") as check, patch.object(host,"_invoke") as invoke:
            for folder in (t.REPO/"src", other, other/"missing"):
                with self.subTest(folder=folder), self.assertRaisesRegex(Problem,"--jest-repo"):
                    host.launch(run,2.5,folder)
            check.assert_not_called()
            invoke.assert_not_called()
        self.assertFalse((run/trial.RECEIPT).exists())

    def test_old_unknown_or_offline_never_launches(self):
        run = self.copy("b")
        with patch("prreview.health.verify"), patch.object(host,"_invoke") as call:
            with patch.object(preflight,"check",return_value=("bad",dict(
                        self.data(), latest_version="3.2.2",status="different"))):
                with self.assertRaises(Problem):
                    host.launch(run,2)
            with patch.object(preflight,"check",side_effect=Problem("offline")):
                with self.assertRaises(Problem):
                    host.launch(run,2)
            for cap in (None, 0, -1, float("nan"), float("inf")):
                with self.assertRaises(Problem):
                    host.launch(run,cap)
            call.assert_not_called()
        self.assertFalse((run/trial.RECEIPT).exists())

    def test_cli_changed_during_launch(self):
        run = self.copy("c")
        with patch("prreview.health.verify"), patch.object(preflight,"check",
                   return_value=(self.example(run,version="3.2.2"),self.data())):
            with self.assertRaisesRegex(Problem,"比較から除外"):
                host.launch(run,2.5)
        record = load(run/"budget.json")["measurement"]
        self.assertEqual(record["condition"]["status"],"cli_mismatch")
        self.assertEqual(record["cli_version"],"3.2.2")

    def recorded(self, slot, *, version=VERSION, model=MODEL, checked=True):
        run = self.copy(slot)
        if checked:
            with patch.object(preflight, "check",return_value=("cli",self.data(version))):
                trial.reserve(run,"claude")
        (run/"done.json").write_text(json.dumps(dict(time="1970-01-01T00:00:03.300Z",n=0)))
        records = [dict(type="system",subtype="init",model=model,claude_code_version=version),*stream()]
        for item in records:
            item["session_id"] = slot
            if item["type"]=="assistant":
                item["message"]["model"] = model
        t.send("usage",run.name,"--collect","claude",stdin=lines(records))
        return run

    def test_comparison_rejects_drift_and_duplicates(self):
        a, b = self.recorded("1"),self.recorded("2")
        self.assertEqual(trial.compare([a,b])["groups"]["claude"]["runs"],2)
        for item in [a, self.recorded("3",model="claude-sonnet-9-2"),
                     self.recorded("4",version="3.2.2"),self.recorded("5",checked=False),
                     self.recorded("6",model="claude-opus-9-1")]:
            with self.subTest(run=item.name), self.assertRaises(Problem):
                trial.compare([a,item])

    def test_prior_result_only_enriched_by_identical_input(self):
        run = self.copy("d")
        events = stream()
        t.send("usage",run.name,"--collect","claude",stdin=lines(events))
        path=run/"budget.json"
        old=load(path)
        for key in (*host.meter.ENVIRONMENT,"condition"):
            del old["measurement"][key]
        path.write_text(json.dumps(old))
        new=deepcopy(events)
        new[-1]["total_cost_usd"]=1
        t.send("usage",run.name,"--collect","claude",stdin=lines(new),result=2)
        self.assertEqual(load(path),old)
        t.send("usage",run.name,"--collect","claude",stdin=lines(events))
        self.assertEqual(load(path)["measurement"]["model_status"],"unknown")

    def test_codex_preflight_and_logged_version_are_separate(self):
        run = self.copy("codex")
        with patch.object(preflight, "check", return_value=("cli",self.data(provider="codex"))):
            trial.reserve(run, "codex")
        events = deepcopy(EXEC)
        events[0].update(cli_version="3.2.2")
        events[-1].update(model="gpt-9.1-test")
        events[-1]["usage"]["reasoning_output_tokens"] = 23
        result = json.loads(t.send("usage",run.name,"--collect","codex",stdin=lines(events)))
        info = result["measurement"]
        self.assertEqual(info["model"], "gpt-9.1-test")
        self.assertEqual(info["thinking_tokens"],23)
        self.assertEqual(info["cli_version"],"3.2.2")
        self.assertEqual(info["condition"]["cli_version"],VERSION)
        self.assertEqual(info["condition"]["status"],"cli_mismatch")


if __name__=="__main__":
    unittest.main()
