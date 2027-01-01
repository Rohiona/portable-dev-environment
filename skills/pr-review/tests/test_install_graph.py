"""The optional graph installer must not touch the base runtime or a live index."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import gettempdir, TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install_graph as graph

LOCK = (graph.SKILL / graph.LOCK).read_text(encoding="utf-8")
WHEEL = "ladybug-0.24.1-cp314-cp314-macosx_15_0_arm64.whl"


class InstallGraph(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.skill = Path(stack.enter_context(TemporaryDirectory(prefix="graph skill ")))
        stack.enter_context(patch.object(graph, "SKILL", self.skill))
        stack.enter_context(patch.dict(os.environ, {
            "PIP_EXTRA_INDEX_URL": "unset", "UV_INDEX": "unset", "DYLD_LIBRARY_PATH": "unset",
            "PYTHONPATH": "unset", "PIP_CONFIG_FILE": "unset",
        }, clear=True))
        self.lock = self.skill / graph.LOCK
        self.lock.write_text(LOCK)
        self.deps = self.skill / ".deps"
        self.target = self.deps / "graph-python"
        self.base = self.deps / "python"
        self.base.mkdir(parents=True)
        (self.base / "keep").touch()
        self.uv = stack.enter_context(patch("install_graph.shutil.which", return_value="uv"))
        self.calls = stack.enter_context(patch("install_graph.subprocess.run", side_effect=self.simulate))
        self.output = stack.enter_context(redirect_stderr(StringIO()))
        stack.enter_context(redirect_stdout(StringIO()))

    def run_cli(self, *args, version=(3, 14)):
        with patch.object(sys, "argv", ["install_graph.py", *args]), patch.object(sys, "version_info", version):
            graph.main()

    def simulate(self, cmd, *, cwd, check, env):
        self.assertTrue(check)
        self.assertNotIn("unset", env.values())
        if "-c" in cmd:
            self.assertEqual(cwd, self.skill)
            self.assertEqual(cmd[:5], [sys.executable, "-I", "-B", "-S", "-c"])
            self.assertIn("import ladybug", cmd[5])
            self.assertIn("ladybug.__version__", cmd[5])
            self.assertEqual(cmd[-2:], [str(self.target), "0.24.1"])
            self.assertTrue((self.target / "ladybug/__init__.py").is_file())
            return
        expected = self.deps if self.target.exists() else Path(gettempdir())
        self.assertEqual(cwd.parent.resolve(), expected.resolve())
        self.assertTrue(cwd.name.startswith("install-graph-"))
        self.assertEqual((cwd / graph.LOCK).read_text(), LOCK)
        self.assertEqual(env["PIP_CONFIG_FILE"], os.devnull)
        self.assertNotIn("DYLD_LIBRARY_PATH", env)
        self.assertTrue({"--no-deps", "--only-binary=:all:", "--require-hashes", graph.PYPI} <= set(cmd))
        self.assertEqual(cmd[cmd.index("-r") + 1], graph.LOCK)
        self.assertIn("ladybug==0.24.1", self.output.getvalue())
        self.assertIn(graph.PYPI, self.output.getvalue())
        self.assertIn("https://files.pythonhosted.org/", self.output.getvalue())
        if "--find-links" in cmd:
            wheels = Path(cmd[cmd.index("--find-links") + 1])
            self.assertEqual(wheels, cwd / "wheels")
            self.assertEqual(list(wheels.iterdir()), [wheels / WHEEL])
        target = Path(cmd[cmd.index("--target") + 1])
        self.assertEqual(target, cwd / "graph-python")
        (target / "ladybug").mkdir(parents=True)
        (target / "ladybug/__init__.py").touch()
        (target / "ladybug-0.24.1.dist-info").mkdir()

    def test_offline_uv_then_verify_without_reinstall(self):
        self.run_cli()
        uv, _ = [call.args[0] for call in self.calls.call_args_list]
        self.assertTrue({"uv", "--offline", "--no-config", "--no-python-downloads", sys.executable} <= set(uv))
        self.calls.reset_mock()
        self.run_cli()
        self.calls.assert_called_once()
        self.assertIn("-c", self.calls.call_args.args[0])
        self.assertTrue((self.base / "keep").is_file())

    def test_uv_offline_with_a_wheel_ignores_stale_index_metadata(self):
        wheels = self.deps / "wheels"
        wheels.mkdir()
        (wheels / WHEEL).touch()
        self.run_cli()
        cmd = self.calls.call_args_list[0].args[0]
        self.assertTrue({"uv", "--offline", "--no-index", "--find-links"} <= set(cmd))

    def test_pip_offline_only_stages_regular_pinned_wheels(self):
        self.uv.return_value = None
        wheels = self.deps / "wheels"
        wheels.mkdir()
        for name in (WHEEL, "index.html", "ladybug-0.24.1.tar.gz", WHEEL.replace("0.24.1", "0.24.0")):
            (wheels / name).touch()
        (wheels / WHEEL.replace("arm64", "x86_64")).symlink_to(wheels / WHEEL)
        self.run_cli()
        pip = self.calls.call_args_list[0].args[0]
        self.assertTrue({"pip", "--isolated", "--no-index", "--find-links"} <= set(pip))

    def test_permission_is_per_invocation_and_keeps_pin_checks(self):
        for uv in ("uv", None):
            self.uv.return_value = uv
            for args in (["--allow-download"], []):
                self.calls.reset_mock()
                self.run_cli(*args)
                cmd = self.calls.call_args_list[0].args[0]
                self.assertEqual(bool({"--offline", "--no-index"} & set(cmd)), not args)
                (self.target / "ladybug/__init__.py").unlink()

    def test_cache_miss_or_import_failure_restores_existing_install(self):
        self.target.mkdir()
        (self.target / "keep").touch()
        for failure in ("install", "-c"):
            def fail(cmd, **kwargs):
                if failure in cmd:
                    raise subprocess.CalledProcessError(1, cmd)
                self.simulate(cmd, **kwargs)

            self.calls.side_effect = fail
            expected = "点検" if failure == "-c" else "了承.*--allow-download"
            with self.subTest(failure=failure), self.assertRaisesRegex(ValueError, expected):
                self.run_cli()
            self.assertEqual(list(self.target.iterdir()), [self.target / "keep"])
            self.assertEqual(set(self.deps.iterdir()), {self.base, self.target})
            self.assertTrue((self.base / "keep").is_file())

    def test_first_install_has_no_rename_and_cleans_partial_copy(self):
        def partial_copy(source, target, **kwargs):
            (target / "partial").touch()
            raise OSError("copy failed")

        with patch.object(Path, "rename", side_effect=PermissionError):
            with patch.object(graph.shutil, "copytree", side_effect=partial_copy), self.assertRaises(OSError):
                self.run_cli()
            self.assertEqual(list(self.deps.iterdir()), [self.base])
            self.run_cli()
            self.assertTrue((self.target / "ladybug/__init__.py").is_file())

    def test_release_wheel_hashes_only_and_no_extra_sources(self):
        self.assertEqual(len(set(re.findall(r"--hash=sha256:([a-f0-9]{64})", LOCK))), 30)
        self.assertIn("fd226b2b2fc72f72006dd131bba0609895a80f6d52d27c520c160971c7cd9b3d", LOCK)
        self.assertNotIn("51c380c0f66af429bc877ceac8ee36f35f07935e121af0dd456263995d4f7d2a", LOCK)
        for content in ("ladybug==0.24.1", LOCK.replace("0.24.1", "0.24.0"),
                        LOCK + "\n--extra-index-url https://example.invalid", LOCK + "\nother==1.0"):
            self.lock.write_text(content)
            with self.assertRaisesRegex(ValueError, "ハッシュ"):
                self.run_cli("--allow-download")
        self.calls.assert_not_called()

    def test_symlink_directories_and_invalid_invocations_fail_closed(self):
        for directory in ("graph-python", "wheels", "openssl3"):
            link = self.deps / directory
            link.symlink_to(self.base)
            with self.assertRaisesRegex(ValueError, "ディレクトリ"):
                self.run_cli("--allow-download")
            link.unlink()
        for version in ((3, 10), (3, 16)):
            with self.assertRaises(SystemExit):
                self.run_cli(version=version)
        with self.assertRaises(SystemExit):
            self.run_cli("--allow-d")
        self.calls.assert_not_called()

    def test_only_darwin_verifier_uses_local_openssl(self):
        openssl = self.deps / "openssl3"
        openssl.mkdir()
        (openssl / "libssl.3.dylib").touch()
        with patch.object(sys, "platform", "darwin"):
            self.run_cli()
            self.assertNotIn("DYLD_LIBRARY_PATH", self.calls.call_args.kwargs["env"])
            (openssl / "libcrypto.3.dylib").touch()
            self.run_cli()
            self.assertEqual(self.calls.call_args.kwargs["env"]["DYLD_LIBRARY_PATH"], str(openssl))
        with patch.object(sys, "platform", "linux"):
            self.run_cli()
            self.assertNotIn("DYLD_LIBRARY_PATH", self.calls.call_args.kwargs["env"])


if __name__ == "__main__":
    main(verbosity=2)
