"""No connections, installations or CLI launches. All external calls are mocked."""

from contextlib import ExitStack
from http.client import HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import preflight as pf
from prreview.core import Problem


class Preflight(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.bin = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.exe = self.bin / "cli"
        self.exe.touch(mode=0o700)
        for provider in ("claude", "codex"):
            (self.bin / provider).symlink_to(self.exe)
        stack.enter_context(patch.dict(os.environ, dict(
            PATH=os.pathsep.join([".", "relative", str(self.bin)]), NODE_OPTIONS="private",
            npm_config_registry="https://example.invalid", API_KEY="private",
        )))
        self.run = stack.enter_context(patch.object(pf.subprocess, "run"))
        self.run.return_value.returncode = 0
        self.run.return_value.stdout = b"1.2.3 (Claude Code)\n"
        self.opener = stack.enter_context(patch.object(pf, "build_opener"))
        self.fetch = self.opener.return_value.open
        self.reply = self.fetch.return_value.__enter__.return_value
        self.reply.status = 200
        self.reply.headers = {}
        self.reply.read.return_value = b'{"name":"@anthropic-ai/claude-code","version":"1.2.3"}'

    def test_symlink_resolved_and_clean_launch(self):
        exe, meta = pf.check("claude")
        self.assertEqual(exe, str(self.exe))
        self.assertEqual(meta, dict(provider="claude", cli_version="1.2.3", latest_version="1.2.3",
                                    checked_at=meta["checked_at"], status="current"))
        self.assertNotIn(exe, json.dumps(meta))
        self.run.assert_called_once()
        args, options = self.run.call_args
        self.assertEqual(args, ([exe, "--version"],))
        self.assertEqual(options["env"]["PATH"], str(self.bin))
        self.assertFalse({"API_KEY", "NODE_OPTIONS", "npm_config_registry"} & options["env"].keys())
        self.assertEqual(options["env"]["HOME"], options["cwd"])
        self.assertEqual(options["env"]["DISABLE_AUTOUPDATER"], "1")
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertGreater(options["timeout"], 0)
        self.opener.assert_called_once()
        handler = self.opener.call_args.args[0]
        self.assertIsInstance(handler, pf.HTTPRedirectHandler)
        self.assertIsNone(handler.redirect_request(None, None, 302, None, {}, "https://example.invalid/"))
        self.fetch.assert_called_once()
        req = self.fetch.call_args.args[0]
        self.assertEqual(self.fetch.call_args.kwargs, {"timeout": 8})
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.full_url, "https://registry.npmjs.org/@anthropic-ai%2fclaude-code/latest")
        self.assertEqual(req.headers, {"Accept": "application/json", "Cache-control": "no-cache"})
        self.reply.read.assert_called_once_with(pf.MAX_BYTES + 1)
        self.fetch.return_value.__exit__.assert_called_once()

    def test_compare_each_invocation_and_detect_any_change(self):
        self.run.return_value.stdout = b"codex-cli 2.3.4"
        for latest, expected in (("2.3.4","current"),("2.3.5","different"),("2.3.3","different")):
            self.reply.read.return_value = json.dumps({"name":"@openai/codex","version":latest}).encode()
            _, meta = pf.check("codex")
            self.assertEqual(meta["status"],expected)
            self.assertEqual(meta["latest_version"],latest)
            self.assertEqual(self.fetch.call_args.args[0].full_url,
                             "https://registry.npmjs.org/@openai%2fcodex/latest")
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(self.opener.call_count, 3)

    def test_bad_or_missing_executable_never_reaches_network(self):
        for invalid in (None, "../cli", "other"):
            with self.assertRaises(Problem):
                pf.check(invalid)
        self.run.assert_not_called()
        for message in (b"1.2.3", b"private 1.2.3 (Claude Code)", b"1.2.3 (Claude Code)\nextra",
                        b"1.2.3-alpha (Claude Code)", b"1.2.3 (Claude Code)"+b" "*130, b"\xff"):
            self.run.return_value.stdout = message
            with self.assertRaises(Problem) as raised:
                pf.check("claude")
            self.assertNotIn("private", str(raised.exception))
        self.run.return_value.stdout = b"1.2.3 (Claude Code)"
        self.run.return_value.returncode = 1
        with self.assertRaises(Problem):
            pf.check("claude")
        self.run.side_effect = subprocess.TimeoutExpired("private", 2)
        with self.assertRaises(Problem):
            pf.check("claude")
        with patch.object(pf.shutil, "which", return_value=None), self.assertRaises(Problem):
            pf.check("claude")
        self.opener.assert_not_called()

    def test_redirect_errors_and_invalid_response_fail_closed(self):
        for status in (302,401,429,500):
            self.reply.status = status
            with self.assertRaises(Problem):
                pf.check("claude")
        self.assertEqual(self.fetch.call_count, 4)
        self.reply.read.assert_not_called()
        self.reply.status = 200
        self.reply.headers["Content-Length"] = str(len(self.reply.read.return_value) + 1)
        with self.assertRaises(Problem):
            pf.check("claude")
        self.reply.headers.clear()
        for body in (b"{}", b"[]", b"\xff", b"not-json", b'{"name":"other","version":"1.2.3"}',
                     b'{"name":"@anthropic-ai/claude-code","version":"1.2.4","version":"1.2.3"}',
                     self.reply.read.return_value+b" "*pf.MAX_BYTES,
                     b'{"name":"@anthropic-ai/claude-code","version":"latest"}'):
            self.reply.read.return_value = body
            with self.assertRaises(Problem):
                pf.check("claude")
        for error in (HTTPException("private"), OSError("private"), TimeoutError()):
            self.fetch.side_effect = error
            with self.assertRaises(Problem) as raised:
                pf.check("claude")
            self.assertNotIn("private", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
