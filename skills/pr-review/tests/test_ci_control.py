"""Only disposable offline fixtures and installed native tools."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import ci_control as probe


class LockChecks(unittest.TestCase):
    def test_invalid_arguments_never_launch(self):
        with patch.object(probe, "_identify") as identify:
            for version in ("", "../1.2.3", "1.2.3; exit", {}, "1.2", ">= 1.2.3"):
                self.assertFalse(probe.check("terraform", version)["confirmed"])
            self.assertFalse(probe.check("shell")["confirmed"])
            identify.assert_not_called()

    def test_mismatch_and_missing(self):
        with patch.object(probe, "_candidates", return_value=()):
            self.assertFalse(probe.check("npm")["confirmed"])
        with (
            patch.object(probe, "_identify", return_value=(("sample",), "1.2.3", {})),
            patch.object(probe, "_trial") as trial,
        ):
            reply = probe.check("npm", "v1.2.4")
            self.assertEqual(reply["version"], "1.2.3")
            self.assertFalse(reply["confirmed"])
            trial.assert_not_called()

    def test_version_manager_is_not_executed(self):
        with tempfile.TemporaryDirectory() as d:
            shim = Path(d) / "command"
            shim.write_text("#!/bin/sh\nexit 2\n")
            shim.chmod(0o700)
            with (
                patch.object(probe, "_candidates", return_value=[(shim,)]),
                patch.object(probe, "_run") as run,
            ):
                reply = probe.check("terraform")
                self.assertFalse(reply["confirmed"])
                run.assert_not_called()

    def test_timeout_or_invalid_output(self):
        with patch.object(probe, "_identify", side_effect=subprocess.TimeoutExpired(["x"], 2)):
            self.assertIn("時間切れ", probe.check("npm")["reason"])
        with patch.object(probe, "_identify", side_effect=ValueError("untrusted")):
            reply = probe.check("terraform")
            self.assertFalse(reply["confirmed"])
            self.assertNotIn("untrusted", str(reply))

    def test_interrupted_or_different_failure_is_not_confirmation(self):
        def simulated(_, args, dest, env):
            self.assertNotIn("INHERITED_KEY", env)
            self.assertEqual(env["HOME"], str(dest.parent))
            self.assertEqual(env["CHECKPOINT_DISABLE"], "1")
            self.assertEqual(env["npm_config_offline"], "true")
            self.assertEqual(env["npm_config_ignore_scripts"], "true")
            self.assertNotEqual(env["npm_config_userconfig"], "/missing-data")
            if kind == "npm":
                self.assertIn("--offline", args)
                self.assertIn("--ignore-scripts", args)
                lock = dest / "package-lock.json"
                normal = '{"packages":{"node_modules/first":{}}}'
                extra = '{"packages":{"node_modules/first":{}, "node_modules/second":{}}}'
            else:
                self.assertIn("-backend=false", args)
                self.assertTrue(any(arg.startswith("-plugin-dir=") for arg in args))
                self.assertTrue(
                    all(
                        not os.access(f, os.X_OK) for f in dest.parent.rglob("terraform-provider-*")
                    )
                )
                lock = dest / ".terraform.lock.hcl"
                normal = 'provider "localhost.localdomain/sample/first" {}'
                extra = normal + '\nprovider "localhost.localdomain/sample/second" {}'
            if dest.name == "baseline":
                lock.write_text(normal)
            if dest.name == "write":
                lock.write_text(extra)
            if dest.name == "frozen":
                return 1, "", "unrelated installation error"
            return 0, "", ""

        with (
            patch.dict(
                os.environ, INHERITED_KEY="do not copy", npm_config_userconfig="/missing-data"
            ),
            patch.object(
                probe, "_identify", return_value=(("x",), "1.2.3", {"platform": "test_arch"})
            ),
            patch.object(probe, "_run", simulated),
        ):
            for kind in ("terraform", "npm"):
                result = probe.check(kind)
                self.assertFalse(result["confirmed"])
                self.assertEqual(result["observations"]["frozen"]["exit"], 1)
                self.assertFalse(result["observations"]["frozen"]["rejected"])
                self.assertNotIn("unrelated", str(result))

    def assert_local(self, kind):
        result = probe.check(kind)
        if result["version"] is None:
            self.skipTest(f"No installed {kind} available to the isolated check")
        self.assertNotIn(str(Path.home()), json.dumps(result))
        self.assertTrue(result["confirmed"], result)
        rows = result["observations"]
        self.assertEqual([row["exit"] for row in rows.values()], [0, 0, 0, 1])
        self.assertTrue(rows["write"]["added"])
        self.assertFalse(rows["frozen"]["modified"])
        self.assertTrue(rows["frozen"]["rejected"])
        self.assertEqual(result, probe.check(kind, result["version"] + "\n"))

    def test_local_terraform_control(self):
        self.assert_local("terraform")

    def test_local_npm_control(self):
        self.assert_local("npm")


if __name__ == "__main__":
    unittest.main(verbosity=2)
