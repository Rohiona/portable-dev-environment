"""Exercise the installer in disposable directories, with all subprocesses mocked."""

from contextlib import ExitStack, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install


class OfflineInstall(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.skill = Path(stack.enter_context(TemporaryDirectory(prefix="local skill ")))
        stack.enter_context(patch.object(install, "SKILL", self.skill))
        stack.enter_context(patch.object(install, "CLI", self.skill / "scripts/pr-review"))
        stack.enter_context(patch.dict(os.environ, {
            "NPM_CONFIG_REGISTRY": "https://example.invalid", "npm_config_offline": "false",
            "UV_INDEX": "https://example.invalid", "PIP_EXTRA_INDEX_URL": "https://example.invalid",
            "NODE_OPTIONS": "unset", "npm_config_userconfig": "unset",
        }, clear=True))
        self.uv = stack.enter_context(patch("install.shutil.which", return_value="uv"))
        self.calls = stack.enter_context(patch("install.subprocess.run", side_effect=self.simulate))
        self.output = stack.enter_context(redirect_stderr(StringIO()))
        self.node = self.skill / "node_modules"
        self.python = self.skill / ".deps/python"
        self.lock = self.skill / "package-lock.json"
        root = {"dependencies": {"@sample/core": "1.2.3"}}
        self.packages = {"": root}
        for path, version in (("node_modules/@sample/core", "1.2.3"),
                              ("node_modules/@sample/core/node_modules/nested", "4.5.6")):
            name = path.split("node_modules/")[-1]
            self.packages[path] = dict(
                version=version, integrity="sha512-" + "A" * 86 + "==",
                resolved=f"{install.NPM}{name}/-/{name.split('/')[-1]}-{version}.tgz",
            )
        (self.skill / "package.json").write_text(json.dumps(root))
        self.lock.write_text(json.dumps(dict(packages=self.packages)))
        (self.skill / "requirements.txt").write_text("lark==1.2.3 \\\n  --hash=sha256:" + "a" * 64)

    def make_node(self, root):
        for path, data in self.packages.items():
            if path:
                (root / path).mkdir(parents=True)
                (root / path / "package.json").write_text(json.dumps(data))

    def make_python(self, dest):
        (dest / "lark").mkdir(parents=True)
        (dest / "lark/__init__.py").touch()
        (dest / "lark-1.2.3.dist-info").mkdir()

    def simulate(self, cmd, *, cwd, check, env=None):
        self.assertTrue(check)
        if cmd == [install.CLI, "verify"]:
            self.assertEqual(cwd, self.skill)
            return
        self.assertNotEqual(cwd, self.skill)
        self.assertTrue(cwd.is_relative_to(self.skill))
        self.assertNotIn("https://example.invalid", env.values())
        self.assertNotIn("unset", env.values())
        self.assertNotIn("npm_config_offline", env)
        self.assertEqual(env["PIP_CONFIG_FILE"], os.devnull)
        if cmd[0] == "npm":
            self.assertEqual(Path(cmd[cmd.index("--prefix") + 1]), cwd)
            self.assertEqual((cwd / "package-lock.json").read_bytes(), self.lock.read_bytes())
            self.assertTrue({"ci", "--ignore-scripts", "--no-audit", "--no-fund", install.NPM} <= set(cmd))
            self.assertIn("@sample/core@1.2.3", self.output.getvalue())
            self.assertIn("nested@4.5.6", self.output.getvalue())
            self.assertIn(install.NPM, self.output.getvalue())
            self.make_node(cwd)
        else:
            self.assertEqual(Path(cmd[cmd.index("--target") + 1]), cwd / "python")
            self.assertTrue({"--require-hashes", "--only-binary=:all:", "--no-deps", install.PYPI} <= set(cmd))
            self.assertIn("lark==1.2.3", self.output.getvalue())
            self.assertIn(install.PYPI, self.output.getvalue())
            if "--find-links" in cmd:
                wheels = Path(cmd[cmd.index("--find-links") + 1])
                self.assertEqual(wheels, cwd / "wheels")
                self.assertEqual([p.name for p in wheels.iterdir()], ["lark-1.2.3-py3-none-any.whl"])
            self.make_python(cwd / "python")

    def run_cli(self, *args):
        with patch.object(sys, "argv", ["install.py", *args]):
            install.main()

    def test_offline_by_default_then_no_reinstall(self):
        self.run_cli("--deps-only")
        npm, uv, verify = [call.args[0] for call in self.calls.call_args_list]
        self.assertIn("--offline", npm)
        self.assertIn("--offline", uv)
        self.assertIn("--no-python-downloads", uv)
        self.assertEqual(verify, [install.CLI, "verify"])
        self.calls.reset_mock()
        self.run_cli("--deps-only")
        self.calls.assert_called_once_with(verify, check=True, cwd=self.skill)

    def test_uv_offline_with_a_wheel_ignores_stale_index_metadata(self):
        self.make_node(self.skill)
        wheels = self.skill / ".deps/wheels"
        wheels.mkdir(parents=True)
        (wheels / "lark-1.2.3-py3-none-any.whl").touch()
        self.run_cli("--deps-only")
        cmd = self.calls.call_args_list[0].args[0]
        self.assertTrue({"uv", "--offline", "--no-index", "--find-links"} <= set(cmd))

    def test_pip_uses_only_local_wheels_and_keeps_node(self):
        self.make_node(self.skill)
        self.uv.return_value = None
        wheels = self.skill / ".deps/wheels"
        wheels.mkdir(parents=True)
        (wheels / "lark-1.2.3-py3-none-any.whl").touch()
        (wheels / "index.html").touch()
        self.run_cli("--deps-only")
        pip, _ = [call.args[0] for call in self.calls.call_args_list]
        self.assertTrue({"pip", "--isolated", "--no-index", "--find-links"} <= set(pip))
        self.assertNotIn(install.NPM, self.output.getvalue())

    def test_permission_is_explicit_and_only_for_this_invocation(self):
        self.make_python(self.python)
        self.run_cli("--deps-only", "--allow-download")
        npm, _ = [call.args[0] for call in self.calls.call_args_list]
        self.assertNotIn("--offline", npm)
        self.assertNotIn(install.PYPI, self.output.getvalue())
        (self.node / "@sample/core/node_modules/nested/package.json").write_text('{"version":"4.5.5"}')
        self.calls.reset_mock()
        self.run_cli("--deps-only")
        npm, _ = [call.args[0] for call in self.calls.call_args_list]
        self.assertIn("--offline", npm)

    def test_permission_keeps_python_hash_and_index_checks(self):
        self.make_node(self.skill)
        for uv in ("uv", None):
            self.uv.return_value = uv
            self.calls.reset_mock()
            self.run_cli("--deps-only", "--allow-download")
            python, _ = [call.args[0] for call in self.calls.call_args_list]
            self.assertIn(uv or "pip", python)
            self.assertFalse({"--offline", "--no-index"} & set(python))
            (self.python / "lark/__init__.py").unlink()

    def test_cache_miss_and_verification_failure_both_preserve_existing_install(self):
        for path in (self.node, self.python):
            path.mkdir(parents=True)
            (path / "keep").touch()
        for failed in ("npm", "uv", install.CLI):
            def fail(cmd, **kwargs):
                if cmd[0] == failed:
                    raise subprocess.CalledProcessError(1, cmd)
                self.simulate(cmd, **kwargs)

            self.calls.side_effect = fail
            expected = "点検" if failed == install.CLI else "了承.*--allow-download"
            with self.subTest(failed=failed), self.assertRaisesRegex(ValueError, expected):
                self.run_cli("--deps-only")
            for path in (self.node, self.python):
                self.assertEqual(list(path.iterdir()), [path / "keep"])
            self.assertEqual(list(self.python.parent.iterdir()), [self.python])

    def test_link_only_mode_never_installs(self):
        with patch("install.plan", return_value=[]), patch("install.connect") as connect:
            self.run_cli("--codex", "--offline")
            connect.assert_called_once()
        self.calls.assert_called_once_with([install.CLI, "verify"], check=True, cwd=self.skill)

    def test_invalid_modes_do_not_run(self):
        for args in (("--deps-only", "--allow-d"), ("--offline", "--codex", "--allow-download"),
                     ("--deps-only", "--offline"), ("--deps-only", "--repo", ".")):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.run_cli(*args)
        self.calls.assert_not_called()

    def test_custom_download_sources_rejected_even_with_permission(self):
        requirements = self.skill / "requirements.txt"
        original = requirements.read_text()
        requirements.write_text(original + "\n--extra-index-url https://example.invalid")
        with self.assertRaisesRegex(ValueError, "Lark"):
            self.run_cli("--deps-only", "--allow-download")
        requirements.write_text(original)
        self.packages["node_modules/@sample/core"]["resolved"] = "https://example.invalid/core.tgz"
        self.lock.write_text(json.dumps(dict(packages=self.packages)))
        with self.assertRaisesRegex(ValueError, "npm"):
            self.run_cli("--deps-only", "--allow-download")
        self.calls.assert_not_called()


if __name__ == "__main__":
    main(verbosity=2)
