"""End-to-end checks against synthetic Git objects, the index and working files."""

from __future__ import annotations

import json
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

CHECK = Path(__file__).resolve().parents[1] / "scripts/check.py"
sys.path.insert(0, str(CHECK.parent))
import baseline
from policy import Policy
POLICY = {"source": "src", "layers": {"screen": ["screen"], "sensor": ["sensor"]}}
EDGE_A = 'import "../sensor/first.ts";\n'
EDGE_B = 'import "../sensor/second.ts";\n'
PAGE = "src/screen/page.ts"
PUSH = CHECK.parents[1] / "hooks/pre_push.py"


class BaselineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CODEX_", "CLAUDE"))}
        # Each CLI runs as a standalone user in an isolated, synthetic home and repository.
        self.env["HOME"] = str(self.root / "test-home")
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-q", "-b", "trunk")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.write(".gitignore", ".local-tools/\n")
        self.write(PAGE, EDGE_A)
        self.write("src/sensor/first.ts", "export {};")
        self.write("src/sensor/second.ts", "export {};")
        self.write("tsconfig.json", '{"compilerOptions":{"paths":{"field":["./src/screen/page.ts"]}}}')
        self.settings()
        self.save()
        self.git("switch", "-qc", "experiment")
        self.baseline = self.root / ".local-tools/architecture-baseline.json"

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True, env=self.env).strip()

    def write(self, path, body):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(body, encoding="utf-8")

    def settings(self, **extra):
        self.write(".local-tools/architecture.json", json.dumps(POLICY | extra))

    def save(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "sample")

    def run_cli(self, *args, code=0):
        run = subprocess.run(
            [sys.executable, "-B", str(CHECK), *args], cwd=self.root,
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        if code == 2:
            self.assertTrue(run.stderr.strip())
        return run

    def findings(self, *args, code=1):
        return json.loads(self.run_cli(*args, "--json", code=code).stdout)

    def test_equal_counts_different_targets_are_not_cancelled(self):
        self.write(PAGE, EDGE_B)
        rows = self.findings("--base", "trunk")
        self.assertEqual([r["key"] for r in rows], [["dependency", PAGE, "sensor/second.ts"]])

    def test_lines_are_for_display_only(self):
        self.write(PAGE, "\n\n// moved down\n" + EDGE_A)
        self.assertEqual(self.run_cli("--base", "trunk").stdout, "")

    def test_identical_keys_have_multiplicity(self):
        self.write(PAGE, EDGE_A * 3)
        rows = self.findings("--base", "trunk")
        self.assertEqual([r["line"] for r in rows], [2, 3])
        self.save()
        self.write(PAGE, EDGE_A)
        self.assertEqual(self.findings("--base", "HEAD", code=0), [])

    def test_rename_is_new_including_untracked_file(self):
        (self.root / PAGE).rename(self.root / "src/screen/new name.ts")
        rows = self.findings("--base", "trunk")
        self.assertEqual([r["file"] for r in rows], ["src/screen/new name.ts"])

    def test_branch_uses_fork_not_tip_and_includes_committed_changes(self):
        self.write(PAGE, EDGE_B)
        self.save()
        self.git("switch", "-q", "trunk")
        self.write(PAGE, EDGE_B + "// unrelated\n")
        self.save()
        self.git("switch", "-q", "experiment")
        self.assertEqual(self.findings("--base", "trunk")[0]["key"][-1], "sensor/second.ts")

    def test_staged_reads_index_and_ignores_dirty_and_untracked(self):
        self.write(PAGE, EDGE_B)
        self.git("add", PAGE)
        self.write(PAGE, "export {};")
        self.write("src/screen/extra.ts", EDGE_A)
        before = self.git("status", "--porcelain")
        rows = self.findings("--staged")
        self.assertEqual([r["key"] for r in rows], [["dependency", PAGE, "sensor/second.ts"]])
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.git("add", PAGE)
        self.write(PAGE, EDGE_B)
        self.assertEqual(self.findings("--staged", code=0), [])

    def test_index_config_and_assets_are_isolated(self):
        self.write(PAGE, 'import "field";\nimport "./picture.svg?raw";')
        self.write("src/screen/picture.svg", "<svg/>")
        self.save()
        self.write("tsconfig.json", '{"compilerOptions":{"paths":{"field":["./src/sensor/first.ts"]}}}')
        self.git("add", "tsconfig.json")
        self.write("tsconfig.json", "{broken")
        (self.root / "src/screen/picture.svg").unlink()
        rows = self.findings("--staged")
        self.assertEqual([r["key"] for r in rows], [["dependency", PAGE, "sensor/first.ts"]])

    def test_staged_package_changes_use_the_right_manifest(self):
        self.write("package.json", '{"workspaces":["src/*"]}')
        self.write("src/sensor/package.json", '{"name":"station","main":"first.ts"}')
        self.write(PAGE, 'import "station";')
        self.save()
        self.write("src/sensor/package.json", '{"name":"station","main":"second.ts"}')
        self.git("add", "src/sensor/package.json")
        self.write("src/sensor/package.json", '{"name":"station","main":"first.ts"}')
        self.assertEqual(self.findings("--staged")[0]["key"][-1], "sensor/second.ts")

    def test_staged_deleted_source_is_not_replaced_with_working_file(self):
        self.git("rm", "-q", PAGE)
        self.write(PAGE, EDGE_B)
        self.assertEqual(self.findings("--staged", code=0), [])

    def test_explicit_all_does_not_require_an_inactive_baseline(self):
        self.settings(severity={"dependency": "off"}, scope={"dependency": "new"})
        self.assertEqual(self.run_cli().stdout, "")

    def test_generated_baseline_has_a_machine_readable_origin(self):
        self.settings(scope={"dependency": "new"})
        result = self.run_cli("--generate-baseline", "--json")
        self.assertEqual(json.loads(result.stdout)["commit"], self.git("rev-parse", "HEAD"))
        status = json.loads(self.run_cli("--status", "--json").stdout)
        self.assertEqual(status["scope"]["dependency"], "new")
        self.assertEqual(status["baseline"]["commit"], self.git("rev-parse", "HEAD"))

    def test_stepping_over_a_bad_merge_is_not_allowed(self):
        self.git("switch", "-qc", "other")
        self.write(PAGE, EDGE_B)
        self.save()
        self.git("switch", "-q", "experiment")
        self.write(PAGE, 'export const conflict = true;\n')
        self.save()
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("merge", "other")
        self.run_cli("--staged", code=2)

    def test_explicit_all_and_new_rules_are_independent(self):
        self.write("src/unknown.ts", "export {};")
        self.save()
        self.settings(scope={"unknown-layer": "all", "dependency": "new"})
        rows = self.findings("--base", "HEAD")
        self.assertEqual([r["rule"] for r in rows], ["unknown-layer"])
        self.assertEqual(len(self.findings("--full")), 2)

    def test_persisted_baseline_is_head_and_records_counts(self):
        self.write(PAGE, EDGE_A + EDGE_B)
        self.run_cli("--generate-baseline")
        data = json.loads(self.baseline.read_text())
        self.assertEqual(data["commit"], self.git("rev-parse", "HEAD"))
        self.assertEqual(data["entries"], [{"key": ["dependency", PAGE, "sensor/first.ts"], "count": 1}])
        self.assertEqual(self.findings("--baseline", str(self.baseline))[0]["key"][-1], "sensor/second.ts")
        self.settings(scope={"dependency": "new"})
        self.assertEqual(self.findings()[0]["key"][-1], "sensor/second.ts")
        self.write(PAGE, EDGE_A)
        self.assertEqual(self.run_cli().stdout, "")

    def test_missing_incompatible_or_corrupt_baseline_fails_closed(self):
        self.settings(scope={"dependency": "new"})
        self.run_cli(code=2)
        self.run_cli("--generate-baseline")
        self.run_cli("--include-tests", code=2)
        self.settings(scope={"dependency": "new"}, testPatterns=["**/sandbox.ts"])
        self.run_cli(code=2)
        self.baseline.write_text('{"entries":[]}')
        self.run_cli(code=2)

    def test_invalid_ref_or_policy_stops(self):
        self.run_cli("--base", "nothing-here", code=2)
        self.run_cli("--base", "trunk", "--staged", code=2)
        self.settings(scope={"dependency": "typo"})
        self.run_cli(code=2)
        self.settings(scope={"not-a-rule": "new"})
        self.run_cli(code=2)

    def test_modes_with_incompatible_bases(self):
        self.run_cli("--staged", "--generate-baseline", code=2)
        self.assertFalse(self.baseline.exists())
        self.run_cli("--base", "trunk", "--baseline", "another.json", code=2)

    def test_empty_base_cannot_be_saved_or_compared_to_an_empty_index(self):
        self.git("rm", "-qr", "src")
        self.save()
        self.run_cli("--generate-baseline", code=2)
        self.run_cli("--staged", code=2)
        self.assertFalse(self.baseline.exists())

    def test_ambiguous_bases_and_non_root(self):
        top = (str(self.root) + "\n").encode()
        with patch.object(baseline, "git", side_effect=[top, b"head", b"other", b"a\nb\n"]):
            with self.assertRaisesRegex(ValueError, "分岐点"):
                baseline.comparison_commit(self.root, "trunk")
        with patch.object(baseline, "git", side_effect=[top, b"head"]):
            with self.assertRaisesRegex(ValueError, "ルート"):
                baseline.comparison_commit(self.root / "src")

    def test_fingerprint_tracks_scripts_lock_and_options_but_not_hints(self):
        policy = Policy(self.root / ".local-tools/architecture.json")
        self.settings(hints={"dependency": "Use a port."})
        updated = Policy(self.root / ".local-tools/architecture.json")
        self.write("scripts/rules.mjs", "v1")
        self.write("package-lock.json", "{}")
        with patch.object(baseline, "__file__", str(self.root / "scripts/baseline.py")):
            def sig():
                return baseline.fingerprint(policy, False, False)
            original = sig()
            self.assertEqual(original, baseline.fingerprint(updated, False, False))
            self.assertNotEqual(original, baseline.fingerprint(policy, False, True))
            self.write("scripts/rules.mjs", "v2")
            modified = sig()
            self.assertNotEqual(original, modified)
            self.write("package-lock.json", '{"name":"observatory"}')
            self.assertNotEqual(modified, sig())

    def test_invalid_record_version_count_and_duplicate_key(self):
        item = {"key": ["dependency", PAGE, "sensor/first.ts"], "count": 1}
        record = {"format":"architecture-check", "version":1, "commit":"1"*40,
                  "fingerprint":"test", "entries":[item]}
        for change in [{"version":2}, {"version":True}, {"entries":[item, item]},
                       *({"entries":[item | {"count":n}]} for n in (0, -1, True, 1.5))]:
            with self.subTest(change=change):
                self.baseline.write_text(json.dumps(record | change))
                with self.assertRaises(ValueError):
                    baseline.load_baseline(self.baseline, "test")

    def test_non_numeric_count_is_an_invalid_record(self):
        record = {"format":"architecture-check", "version":1, "commit":"1"*40, "fingerprint":"test",
                  "entries":[{"key": ["dependency", PAGE, "sensor/first.ts"], "count": "2"}]}
        self.baseline.write_text(json.dumps(record))
        with self.assertRaises(ValueError):
            baseline.load_baseline(self.baseline, "test")

    def test_never_overwrite_unrelated_or_linked_file(self):
        self.baseline.write_text('{"x":1}')
        with self.assertRaises(ValueError):
            baseline.write_baseline(self.baseline, "1"*40, "test", {})
        self.assertEqual(self.baseline.read_text(), '{"x":1}')
        self.baseline.unlink()
        self.baseline.symlink_to("not-created")
        with self.assertRaises(ValueError):
            baseline.write_baseline(self.baseline, "1"*40, "test", {})
        self.assertTrue(self.baseline.is_symlink())

    def test_ignored_external_link_and_submodule_in_index(self):
        self.settings(externalPaths=["src/out"])
        for name in ("src/out/test.ts", "src/.next/generated.ts", "src/node_modules/pkg/index.js"):
            self.write(name, EDGE_B)
            self.git("add", "-f", name)
        policy = Policy(self.root / ".local-tools/architecture.json")
        snap = baseline.GitSnapshot(self.root, policy, None)
        self.assertNotIn("src/.next/generated.ts", snap.blobs)
        self.assertNotIn("src/node_modules/pkg/index.js", snap.blobs)
        self.assertNotIn("out/test.ts", snap.files)
        (self.root / "src/ref").symlink_to("screen")
        self.git("add", "src/ref")
        with self.assertRaises(ValueError):
            baseline.GitSnapshot(self.root, policy, None)
        self.git("update-index", "--force-remove", "src/ref")
        self.git("update-index", "--add", "--cacheinfo", "160000," + self.git("rev-parse", "HEAD") + ",src/sub")
        with self.assertRaises(ValueError):
            baseline.GitSnapshot(self.root, policy, None)
        self.settings(externalPaths=["src/out", "src/sub"])
        self.assertEqual(self.findings("--staged", code=0), [])

    def test_snapshot_uses_staged_manifests_and_local_node_modules(self):
        self.write("package.json", '{"workspaces":["src/*"]}')
        self.write("src/sensor/package.json", '{"name":"station","main":"first.ts"}')
        self.write(PAGE, 'import "station";')
        self.git("add", "-A")
        (self.root / "src/sensor/package.json").unlink()
        self.assertEqual(self.findings("--staged", code=0), [])
        self.write("node_modules/kit/package.json", '{"name":"kit","main":"index.js"}')
        self.write("node_modules/kit/index.js", "export {};")
        self.write("tsconfig.json", '{"compilerOptions":{"paths":{"kit":["./missing/*"]}}}')
        self.write(PAGE, 'import "kit";')
        self.git("add", PAGE, "tsconfig.json")
        self.assertEqual(self.findings("--staged", code=0), [])

    def test_staged_only_new_workspace_cannot_disappear(self):
        self.write("package.json", '{"workspaces":["src/*"]}')
        self.write("src/sensor/package.json", '{"name":"station","main":"second.ts"}')
        self.write(PAGE, 'import "station";')
        self.git("add", "-A")
        (self.root / "src/sensor/package.json").unlink()
        self.assertEqual(self.findings("--staged")[0]["key"][-1], "sensor/second.ts")

    def test_agent_cannot_generate_or_replace_any_baseline(self):
        for key in ("CODEX_THREAD_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            with self.subTest(key=key), patch.dict(self.env, {key:"1"}):
                self.run_cli("--generate-baseline", code=2)
                self.assertFalse(self.baseline.exists())

    def test_status_rejects_broken_baseline(self):
        self.baseline.write_text("[]")
        self.run_cli("--status", "--json", code=2)

    def register(self):
        folder = Path(self.run_cli("--profile-dir").stdout.strip())
        self.assertEqual(folder.parent, Path(self.env["HOME"]) / ".config/architecture-check")
        folder.mkdir(parents=True)
        (folder / "architecture.json").write_text(json.dumps(POLICY | {"scope":{"dependency":"new"}}))
        self.run_cli("--generate-baseline", code=2)
        self.run_cli("--require-shared", "--staged")
        self.assertFalse((folder / self.baseline.name).exists())
        return folder

    def test_profile_required_and_no_config_overrides(self):
        self.run_cli("--require-shared", "--staged", code=2)
        folder = self.register()
        self.run_cli("--config", str(self.root / ".local-tools/architecture.json"), "--require-shared", code=2)
        self.run_cli("--baseline", "local", "--require-shared", code=2)
        (folder / "architecture.json").unlink()
        self.run_cli("--staged", code=2)
        (folder / "architecture.json").symlink_to(self.root / ".local-tools/architecture.json")
        self.run_cli("--staged", code=2)

    def test_shared_profile_precedes_worktree_and_baseline_edits_stop(self):
        self.settings(scope={"dependency":"new"})
        self.run_cli("--generate-baseline")
        folder = self.register()
        record = folder / self.baseline.name
        record.write_bytes(self.baseline.read_bytes())
        self.settings(severity={"dependency":"off"})
        self.run_cli()
        self.write(PAGE, EDGE_B)
        self.assertEqual(self.findings()[0]["key"][-1], "sensor/second.ts")
        info = json.loads(record.read_text())
        info["entries"][0]["key"][-1] = "sensor/second.ts"
        record.write_text(json.dumps(info))
        self.run_cli(code=2)
        self.run_cli("--status", "--json", code=2)
        self.git("add", PAGE)
        self.assertEqual(self.findings("--staged")[0]["key"][-1], "sensor/second.ts")
        del info["checksum"]
        record.write_text(json.dumps(info))
        self.run_cli(code=2)

    def test_two_clones_with_same_name_must_not_share_a_profile(self):
        first = self.register()
        clone = self.root / "another" / self.root.name
        self.git("init", "-q", str(clone))
        other = Path(self.run_cli(str(clone), "--profile-dir").stdout.strip())
        self.assertNotEqual(first, other)
        self.assertEqual(first.parent, other.parent)

    def test_registered_profile_rejects_direct_and_indirect_generation(self):
        folder = self.register()
        for opt in [[], ["--baseline", str(folder / "architecture-baseline.json")],
                    ["--config", ".local-tools/architecture.json",
                     "--baseline", str(folder / "architecture-baseline.json")]]:
            self.run_cli("--generate-baseline", *opt, code=2)
        self.assertFalse((folder / "architecture-baseline.json").exists())

    def test_confirm_only_real_terminal_and_full_commit(self):
        commit = "1" * 40
        for stdin, stderr, answer in [(False, True, commit), (True, False, commit),
                                      (True, True, commit[:8]), (True, True, "2"*40), (True, True, "")]:
            with self.subTest(stdin=stdin, stderr=stderr, answer=answer):
                stream, output = io.StringIO(answer + "\n"), io.StringIO()
                stream.isatty, output.isatty = lambda: stdin, lambda: stderr
                with patch.object(sys, "stdin", stream), patch.object(sys, "stderr", output):
                    with self.assertRaises(ValueError):
                        baseline.confirm_generation(self.baseline, commit, 3)
        with patch.object(sys, "stdin", io.StringIO(commit + "\n")), patch.object(sys, "stderr", io.StringIO()):
            sys.stdin.isatty = sys.stderr.isatty = lambda: True
            baseline.confirm_generation(self.baseline, commit, 3)
            self.assertIn(commit, sys.stderr.getvalue())

    def test_shared_baseline_symlink_fails_even_with_valid_target(self):
        self.settings(scope={"dependency":"new"})
        self.run_cli("--generate-baseline")
        folder = self.register()
        (folder / self.baseline.name).symlink_to(self.baseline)
        self.run_cli("--require-shared", code=2)

    def test_linked_checkout_uses_the_same_git_common_directory(self):
        common = self.root / ".git"
        separate = self.root / "separate"
        separate.mkdir()
        def query(root, *args):
            directory = common if "--git-common-dir" in args else root
            return (str(directory) + "\n").encode()
        with patch.object(baseline, "git", side_effect=query):
            self.assertEqual(baseline.profile_folder(common), baseline.profile_folder(separate))

    def test_valid_baseline_override_cannot_change_registered_settings(self):
        self.settings(scope={"dependency":"new"})
        self.run_cli("--generate-baseline")
        folder = self.register()
        (folder / self.baseline.name).write_bytes(self.baseline.read_bytes())
        self.run_cli("--require-shared")
        self.run_cli("--require-shared", "--baseline", str(self.baseline), code=2)
        self.run_cli("--baseline", str(self.baseline), code=2)

    def test_unregistered_cannot_write_into_another_registration(self):
        for folder in ("architecture-check", "architecture-check-git"):
            dest = Path(self.env["HOME"]) / ".config" / folder / "other/architecture-baseline.json"
            self.run_cli("--generate-baseline", "--baseline", str(dest), code=2)
            self.assertFalse(dest.exists())

    def test_no_abbreviated_flags(self):
        self.run_cli("--sta", code=2)
        self.run_cli("--stag", code=2)
        self.run_cli("--generate-base", code=2)
        self.assertFalse(self.baseline.exists())

    def push_profile(self, **extra):
        self.settings(scope={"dependency":"new"}, **extra)
        self.run_cli("--generate-baseline")
        folder = Path(self.run_cli("--profile-dir").stdout.strip())
        folder.mkdir(parents=True)
        for source in [self.baseline, self.baseline.with_name("architecture.json")]:
            (folder/source.name).write_bytes(source.read_bytes())
        return folder

    def updates(self, *refs):
        zero = "0" * len(self.git("rev-parse", "HEAD"))
        return "".join(f"refs/heads/f{i} {self.git('rev-parse',ref)} refs/heads/f{i} {zero}\n"
                       for i, ref in enumerate(refs))

    def before_push(self, updates, code=0):
        result = subprocess.run([sys.executable, "-I", "-B", str(PUSH), "--require-shared"],
                                input=updates, text=True, cwd=self.root, env=self.env, capture_output=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        if code:
            self.assertTrue(result.stderr.strip())
        return result.stderr

    def test_push_detects_skipped_commit_despite_dirty_fix_or_other_branch(self):
        folder = self.push_profile()
        self.write(PAGE, EDGE_B)
        self.git("add", PAGE)
        self.run_cli("--require-shared", "--staged", code=1)
        self.git("commit", "--no-verify", "-qm", "skipped")
        bad = self.git("rev-parse", "HEAD")
        self.run_cli("--require-shared", "--staged")
        self.write(PAGE, EDGE_A)
        self.run_cli("--require-shared")
        self.assertIn("sensor/second.ts", self.before_push(self.updates(bad), 1))
        self.git("add", PAGE)
        self.git("commit", "-qm", "fixed")
        self.write(PAGE, EDGE_B)
        self.assertEqual(self.before_push(self.updates("HEAD")), "")
        self.assertIn("refs/heads/f1", self.before_push(self.updates("HEAD", bad), 1))
        self.assertEqual(self.before_push(self.updates(bad, bad), 1).count("sensor/second.ts"), 1)
        self.assertEqual((folder/self.baseline.name).read_bytes(), self.baseline.read_bytes())

    def test_push_handles_delete_empty_input_invalid_objects_and_tags(self):
        self.before_push("")
        sha = self.git("rev-parse", "HEAD")
        zero = "0" * len(sha)
        self.before_push(f"(delete) {zero} refs/heads/gone {sha}\n")
        self.before_push(self.updates("HEAD"), 2)
        folder = self.push_profile()
        for row in ["not a ref update\n", f"tip HEAD refs/heads/test {zero}\n",
                    f"tip {'a'*len(sha)} refs/heads/test {zero}\n"]:
            self.before_push(row, 2)
        self.git("tag", "-a", "nightly", "-m", "tag")
        self.before_push(self.updates("nightly"))
        (folder/self.baseline.name).write_text("{}")
        self.before_push(self.updates("HEAD"), 2)

    def test_push_all_rules_and_advisories(self):
        self.push_profile(responsibility={"entry":["screen"]})
        self.write(PAGE, "function render(x) { if (x) return; }")
        self.git("add", PAGE)
        self.git("commit", "-qm", "advisory")
        self.assertIn("[warn/entry-branch]", self.before_push(self.updates("HEAD")))
        self.write("src/new.ts", "export {};")
        self.git("add", "src/new.ts")
        self.git("commit", "-qm", "error")
        self.assertIn("[error/unknown-layer]", self.before_push(self.updates("HEAD"), 1))

    def compare_to_trunk(self, exceptions=None, scope="new"):
        folder = self.push_profile()
        self.git("update-ref", "refs/remotes/upstream/trunk", "HEAD")
        cfg = folder / "architecture.json"
        cfg.write_text(json.dumps(POLICY | {"scope":{"dependency":scope, "placement":"new"}}))
        path = folder.parent.parent / "architecture-check-git" / folder.name / "comparison.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"baseRef":"refs/remotes/upstream/trunk",
                                    "exceptions":exceptions or []}))
        path.chmod(0o400)
        return path

    def test_fork_tracks_tip_instead_of_head_and_ignores_old_saved_entries(self):
        self.write(PAGE, EDGE_B)
        self.git("add", PAGE)
        self.git("commit", "-qm", "topic change")
        topic = self.git("rev-parse", "HEAD")
        path = self.compare_to_trunk()
        self.git("update-ref", "refs/remotes/upstream/trunk", "trunk")
        self.assertEqual(self.findings()[0]["key"][-1], "sensor/second.ts")
        self.assertIn("sensor/second.ts", self.before_push(self.updates(topic), 1))
        self.git("switch", "-q", "trunk")
        self.write(PAGE, EDGE_B + "// upstream change\n")
        self.git("add", PAGE)
        self.git("commit", "-qm", "upstream")
        self.git("update-ref", "refs/remotes/upstream/trunk", "HEAD")
        self.run_cli()
        self.before_push(self.updates("HEAD"))
        self.assertIn("sensor/second.ts", self.before_push(self.updates("HEAD", topic), 1))
        self.git("switch", "-q", "experiment")
        status = json.loads(self.run_cli("--status", "--json").stdout)
        self.assertIsNone(status["baseline"])
        self.assertEqual(status["comparison"]["mergeBase"], self.git("rev-parse", "trunk^"))
        self.assertEqual(status["comparison"]["path"], str(path))
        self.write(PAGE, EDGE_A)
        self.run_cli()
        self.assertIn("sensor/second.ts", self.before_push(self.updates(topic), 1))

    def test_explicit_exceptions_only_apply_to_the_same_key_and_multiplicity(self):
        key = ["dependency", PAGE, "sensor/second.ts"]
        self.compare_to_trunk([{"key":key,"count":1,"reason":"approved test fixture"}])
        self.write(PAGE, EDGE_B)
        self.run_cli("--require-shared")
        self.assertEqual(len(self.findings("--full")), 1)
        self.git("add", PAGE)
        self.assertEqual(self.findings("--staged")[0]["key"], key)
        self.git("commit", "-qm", "approved")
        self.before_push(self.updates("HEAD"))
        self.write(PAGE, EDGE_B*2)
        self.assertEqual(len(self.findings()), 1)
        self.git("add", PAGE)
        self.git("commit", "-qm", "duplicate")
        self.assertEqual(self.before_push(self.updates("HEAD"), 1).count("sensor/second.ts"), 1)

    def test_shared_comparison_rejects_missing_ref_and_no_overrides(self):
        path = self.compare_to_trunk()
        self.run_cli("--base", "HEAD", code=2)
        self.run_cli("--base", "upstream/trunk")
        self.git("update-ref", "-d", "refs/remotes/upstream/trunk")
        self.git("branch", "upstream/trunk")
        self.run_cli(code=2)
        self.run_cli("--staged")
        self.before_push(self.updates("HEAD"), 2)
        path.unlink()
        self.run_cli(code=2)
        self.before_push(self.updates("HEAD"), 2)

    def replace_comparison(self, path, **changes):
        data = json.loads(path.read_text())
        path.unlink()
        path.write_text(json.dumps(data | changes))
        path.chmod(0o400)

    def test_valid_comparison_through_link(self):
        path = self.compare_to_trunk()
        self.run_cli()
        real = path.rename(path.with_name("valid.json"))
        path.symlink_to(real)
        self.run_cli(code=2)
        self.before_push(self.updates("HEAD"), 2)

    def test_local_branch_as_comparison(self):
        path = self.compare_to_trunk()
        # Make the ref exist and include a slash, just like a remote-tracking ref.
        self.git("branch", "topic/trunk")
        self.replace_comparison(path, baseRef="refs/heads/topic/trunk")
        self.run_cli(code=2)

    def test_remote_head_as_comparison(self):
        path = self.compare_to_trunk()
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/upstream/trunk")
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/HEAD"), self.git("rev-parse", "HEAD"))
        self.replace_comparison(path, baseRef="refs/remotes/origin/HEAD")
        self.run_cli(code=2)

    def test_no_fixed_baseline_in_fork_mode(self):
        self.compare_to_trunk()
        record = Path(self.run_cli("--profile-dir").stdout.strip()) / self.baseline.name
        before = record.read_bytes()
        self.run_cli()
        self.run_cli("--generate-baseline", code=2)
        self.assertEqual(record.read_bytes(), before)

    def test_all_rule_exception(self):
        item = {"key":["dependency", PAGE, "sensor/first.ts"], "count":1, "reason":"test"}
        self.compare_to_trunk(exceptions=[item], scope="all")
        self.run_cli(code=2)
        self.before_push(self.updates("HEAD"), 2)

    def test_duplicate_exception_key(self):
        item = {"key":["dependency", PAGE, "sensor/second.ts"], "count":1, "reason":"first"}
        self.compare_to_trunk(exceptions=[item, item | {"count":2, "reason":"second"}])
        self.run_cli(code=2)

    def test_exception_reason_required(self):
        path = self.compare_to_trunk()
        item = {"key":["dependency", PAGE, "sensor/second.ts"], "count":1}
        for value in ("", " \t\n", None, 1):
            with self.subTest(reason=value):
                self.replace_comparison(path, exceptions=[item | {"reason":value}])
                self.run_cli(code=2)

    def test_invalid_exception_and_branch_settings_are_not_silent(self):
        path = self.compare_to_trunk()
        path.chmod(0o600)
        self.run_cli(code=2)
        path.unlink()
        for values in [{"baseRef":"HEAD"}, {"baseRef":"refs/remotes/upstream/trunk~2"},
                       {"exceptions":[{"key":["dependency", PAGE],"count":1}]},
                       {"exceptions":[{"key":["typo", PAGE],"count":1,"reason":"other"}]},
                       {"exceptions":[{"key":["dependency", PAGE],"count":True,"reason":"test"}]},
                       {"entries":[]}]:
            path.write_text(json.dumps({"baseRef":"refs/remotes/upstream/trunk","exceptions":[]} | values))
            path.chmod(0o400)
            self.run_cli(code=2)
            path.unlink()
        path.symlink_to(self.baseline)
        self.run_cli(code=2)

    def test_push_requires_valid_shared_record_even_with_no_finding(self):
        folder = self.push_profile()
        record = folder/self.baseline.name
        record.unlink()
        record.symlink_to(self.baseline)
        self.before_push(self.updates("HEAD"), 2)

    def test_push_empty_tree_stops(self):
        self.compare_to_trunk()
        self.git("rm", "-qr", "src")
        self.git("commit", "-qm", "empty")
        self.before_push(self.updates("HEAD"), 2)

    def test_push_respects_all_scope_for_existing_dependencies(self):
        self.compare_to_trunk(scope="all")
        self.assertEqual(self.findings()[0]["key"][-1], "sensor/first.ts")
        self.assertIn("sensor/first.ts", self.before_push(self.updates("HEAD"), 1))

    def test_baseline_failure_does_not_overwrite_a_good_file(self):
        self.run_cli("--generate-baseline")
        before = self.baseline.read_bytes()
        self.write(PAGE, "export const broken = ;")
        self.save()
        self.run_cli("--generate-baseline", code=2)
        self.assertEqual(self.baseline.read_bytes(), before)

    def test_new_warning_only_and_anonymous_group(self):
        self.settings(responsibility={"entry": ["screen"]})
        self.write(PAGE, "[1].map(x => x ? 1 : 0);\n")
        self.save()
        self.write(PAGE, "\n[1].map(x => x ? 1 : 0);\n[1].map(x => x ? 1 : 0);\n")
        rows = self.findings("--staged", code=0)
        self.assertEqual(rows, [])
        rows = self.findings("--base", "HEAD", code=0)
        self.assertEqual([(r["severity"], r["line"]) for r in rows], [("warn", 3)])
