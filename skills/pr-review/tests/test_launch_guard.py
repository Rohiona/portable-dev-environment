"""Exercise the trial launcher against a disposable, offline executable."""

from contextlib import redirect_stderr, redirect_stdout
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_cli as t
import trial as host
from prreview import preflight, trial
from prreview.core import Problem, stamp


MARKER = "synthetic-private-detail"
FAKE = r"""
from hashlib import sha256
import json, os, sys
from pathlib import Path

folder = Path(__file__).parent
auth = sys.argv[1:] == ["auth", "status", "--json"]
check = dict(
    operation="auth" if auth else "model" if "--print" in sys.argv else "unexpected",
    identity=os.getenv("USER")=="test-user" and os.getenv("LOGNAME")=="test-login",
    filtered=not any(k in os.environ for k in ("CLAUDE_EFFORT", "TRIAL_EXTRA")),
    context=sha256(json.dumps([os.getcwd(), sorted(os.environ.items())]).encode()).hexdigest(),
)
with (folder/"calls").open("a") as log:
    print(json.dumps(check), file=log)

if auth:
    mode = (folder/"mode").read_text()
    if mode == "duplicate":
        print('{"loggedIn":false,"loggedIn":true}')
    elif mode == "broken":
        print(marker)
    else:
        state = "false" if mode == "string" else mode not in ("out", "false")
        print(json.dumps(dict(loggedIn=state, account=marker)))
    print("diagnostic " + marker, file=sys.stderr)
    sys.exit(int(mode in ("out", "bad-status")))

print(json.dumps(dict(type="error", message=marker)))
print("Unexpected failure, token=" + marker, file=sys.stderr)
sys.exit(7)
"""


class LaunchGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        cls.template = t.RUNS/t.start_again()

    def setUp(self):
        self.run_dir = t.RUNS/self._testMethodName
        shutil.copytree(self.template, self.run_dir)
        folder = Path(t.TMP.name)/("fake-" + self._testMethodName)
        folder.mkdir()
        self.log = folder/"calls"
        self.mode = folder/"mode"
        binary = folder/"claude"
        binary.write_text(f"#!{sys.executable}\nmarker={MARKER!r}\n" + FAKE)
        binary.chmod(0o700)
        check = dict(provider="claude", cli_version="3.2.1", latest_version="3.2.1",
                     checked_at=stamp(), status="current")
        for stub in (
            patch.dict(os.environ, PATH=str(folder), USER="test-user", LOGNAME="test-login",
                       TRIAL_EXTRA="outside", CLAUDE_EFFORT="outside"),
            patch("prreview.health.verify"),
            patch.object(preflight, "check", return_value=(str(binary), check)),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    def attempt(self, mode, expected=None):
        self.mode.write_text(mode)
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output), self.assertRaises(Problem) as error:
            host.launch(self.run_dir, 2.5)
        self.assertNotIn(MARKER, str(error.exception) + output.getvalue())
        if expected is not None:
            self.assertIn(expected, str(error.exception))
        for path in self.run_dir.rglob("*"):
            if path.is_file() and not path.is_symlink():
                self.assertNotIn(MARKER.encode(), path.read_bytes(), path.name)
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_failed_login_then_start_once_with_same_context(self):
        calls = self.attempt("out", "未ログイン")
        self.assertEqual([c["operation"] for c in calls], ["auth"])
        self.assertFalse((self.run_dir/trial.RECEIPT).exists())
        calls = self.attempt("in", "終了値 7")
        self.assertEqual([c["operation"] for c in calls], ["auth", "auth", "model"])
        self.assertTrue(all(c["identity"] and c["filtered"] for c in calls))
        self.assertEqual(calls[-2]["context"], calls[-1]["context"])
        self.assertTrue((self.run_dir/trial.RECEIPT).is_file())
        # A nonzero exit after launch does not establish zero usage.
        calls = self.attempt("in", "開始済み")
        self.assertEqual(sum(c["operation"] == "model" for c in calls), 1)

    def test_invalid_status_never_reserves_the_run(self):
        for mode in ("broken", "string", "false", "bad-status", "duplicate"):
            with self.subTest(mode=mode):
                calls = self.attempt(mode)
                self.assertTrue(calls and all(c["operation"] == "auth" for c in calls))
                self.assertFalse((self.run_dir/trial.RECEIPT).exists())

    def test_timeout_and_spawn_failure_do_not_spend_a_run(self):
        with patch.object(host.subprocess, "run", side_effect=subprocess.TimeoutExpired("status", 12)), \
                self.assertRaisesRegex(Problem, "時間切れ"):
            host.launch(self.run_dir, 2.5)
        self.assertFalse((self.run_dir/trial.RECEIPT).exists())
        with patch.object(host, "confirm_login"), \
                patch.object(host.subprocess, "Popen", side_effect=FileNotFoundError(2, MARKER)), \
                self.assertRaisesRegex(Problem, "再試行") as raised:
            host.launch(self.run_dir, 2.5)
        self.assertNotIn(MARKER, str(raised.exception))
        self.assertFalse((self.run_dir/trial.RECEIPT).exists())
        self.assertEqual([c["operation"] for c in self.attempt("in")], ["auth", "model"])

    def test_diagnostics_only_report_known_categories(self):
        for fragment, category in [("not logged in", "認証"), ("unknown option", "オプション"),
                                   ("rate limit", "利用制限"), ("ECONNREFUSED", "通信")]:
            message = host.diagnostic(BytesIO((fragment + MARKER).encode()), BytesIO())
            self.assertIn(category, message)
            self.assertNotIn(MARKER, message)
        event = dict(type="result", subtype="error_max_budget_usd", result=MARKER)
        message = host.diagnostic(BytesIO(), BytesIO(json.dumps(event).encode()))
        self.assertIn("予算", message)
        self.assertNotIn(MARKER, message)
        self.assertIsNone(host.diagnostic(BytesIO(MARKER.encode()), BytesIO(b"bad JSON")))

    def test_concurrent_launch_calls_auth_and_reviewer_once(self):
        self.mode.write_text("in")

        def start(_):
            with self.assertRaises(Problem) as raised:
                host.launch(self.run_dir, 2.5)
            return str(raised.exception)

        with ThreadPoolExecutor(max_workers=2) as executor:
            errors = list(executor.map(start, range(2)))
        self.assertEqual(sum("開始済み" in error for error in errors), 1)
        self.assertEqual(sum("終了値 7" in error for error in errors), 1)
        self.assertEqual([json.loads(c)["operation"] for c in self.log.read_text().splitlines()],
                         ["auth", "model"])


if __name__ == "__main__":
    unittest.main()
