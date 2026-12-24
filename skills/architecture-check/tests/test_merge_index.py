"""Exercise staged comparisons in isolated synthetic repositories."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CHECK = Path(__file__).resolve().parents[1] / "scripts/check.py"
PAGE = "src/screen/page.ts"
FIRST = 'import "../sensor/first.ts";\n'
SECOND = 'import "../sensor/second.ts";\n'
POLICY = {"source": "src", "layers": {"screen": ["screen"], "sensor": ["sensor"]},
          "scope": {"dependency": "new"}}


class MergeIndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root = home / "repo"
        self.root.mkdir()
        self.env = dict(PATH=os.environ["PATH"], HOME=str(home),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        # A .git file instead of a directory forces the checker to ask Git for MERGE_HEAD.
        self.git("init", "-q", "-b", "trunk", "--template=", "--separate-git-dir", str(home / "metadata"))
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.merge_head = self.root / self.git("rev-parse", "--git-path", "MERGE_HEAD")
        self.write(".local-tools/architecture.json", json.dumps(POLICY))
        self.write("src/sensor/first.ts", "export {};")
        self.write("src/sensor/second.ts", "export {};")
        self.git("add", "src/sensor")
        self.commit(FIRST)

    def git(self, *args, code=0):
        run = subprocess.run(["git", *args], cwd=self.root, env=self.env, text=True, capture_output=True)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return run.stdout.strip()

    def write(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def stage(self, body):
        self.write(PAGE, body)
        self.git("add", PAGE)

    def commit(self, body):
        self.stage(body)
        self.git("commit", "-qm", "sample")
        return self.git("rev-parse", "HEAD")

    def branch(self, name, body):
        self.git("switch", "-qc", name)
        tip = self.commit(body)
        self.git("switch", "-q", "trunk")
        return tip

    def findings(self, mode, code):
        run = subprocess.run(
            [sys.executable, "-B", str(CHECK), "--json", *mode],
            cwd=self.root, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        if code == 2:
            self.assertTrue(run.stderr.strip())
            self.assertNotIn("Traceback", run.stderr)
            return []
        return [(r["rule"], r["key"], r["severity"]) for r in json.loads(run.stdout)]

    def check(self, *targets, mode=("--staged",)):
        actual = self.findings(mode, int(bool(targets)))
        expected = [("dependency", ["dependency", PAGE, f"sensor/{name}.ts"], "error") for name in targets]
        self.assertEqual(actual, expected)

    def test_without_merge_checks_head_only(self):
        self.branch("topic", FIRST + SECOND)
        self.stage(FIRST + SECOND)
        self.write(PAGE, FIRST)
        self.check("second")

    def test_incoming_change_is_existing_only_for_staged_new(self):
        self.branch("topic", FIRST + SECOND)
        self.git("merge", "--no-ff", "--no-commit", "topic")
        self.check()
        self.check("second", mode=("--base", "HEAD"))
        self.write(".local-tools/architecture.json", json.dumps(POLICY | {"scope": {"dependency": "all"}}))
        self.check("first", "second")

    def test_conflict_counts_only_excess_per_key(self):
        self.branch("topic", "// topic\n" + FIRST * 3)
        self.commit("// trunk\n" + FIRST * 2)
        self.git("merge", "topic", code=1)
        self.findings(("--staged",), 2)
        # HEAD has two, the incoming side added two since the common ancestor.
        self.stage(FIRST * 4)
        self.write(PAGE, FIRST * 5 + SECOND)
        self.write("src/screen/other.ts", SECOND)
        self.check()
        self.stage(FIRST * 5 + SECOND)
        self.write(PAGE, "export {};")
        self.check("first", "second")

    def test_deletion_on_incoming_side_does_not_reduce_head_counts(self):
        self.branch("topic", SECOND)
        self.git("merge", "--no-ff", "--no-commit", "topic")
        self.stage(FIRST + SECOND)
        self.check()

    def test_deletion_on_head_does_not_restore_ancestor_credit(self):
        self.branch("topic", FIRST * 2)
        self.commit("export {};\n")
        self.git("merge", "topic", code=1)
        self.stage(FIRST * 2)
        self.check("first")

    def test_each_parent_uses_its_own_merge_base(self):
        # Construct a multi-parent merge index with intentionally overlapping keys.
        first = self.branch("earlier", FIRST * 2)
        self.commit("// new fork\n" + FIRST * 2)
        second = self.branch("later", FIRST * 4)
        self.stage(FIRST * 6)
        self.merge_head.write_text(f"{first}\n{second}\n")
        self.check("first")  # 6 - (2 + (2 - 1) + (4 - 2))

    def test_only_constant_added_during_resolution_is_new(self):
        policy = {"sources": ["src"], "severity": {"as-const": "error"}, "scope": {"as-const": "new"}}
        self.write(".local-tools/architecture.json", json.dumps(policy))
        ours = 'export const SKY_A = 1;\n'
        theirs = 'export const SKY_B = 2;\n'
        self.branch("topic", theirs)
        self.commit(ours)
        self.git("merge", "topic", code=1)
        self.stage(ours + theirs)
        self.assertEqual(self.findings(("--staged",), 0), [])
        self.stage(ours + theirs + "export const SKY_C = 3;\n")
        self.write(PAGE, ours)
        self.assertEqual(self.findings(("--staged",), 1), [("as-const", ["as-const", PAGE, "SKY_C"], "error")])

    def cross_merge(self, left, right, ours, incoming):
        # The branches each merged the other's earlier tip independently.
        a = self.branch("left", left)
        b = self.branch("right", right)
        self.stage(ours)
        head = self.git("commit-tree", self.git("write-tree"), "-p", a, "-p", b, "-m", "left first")
        self.git("switch", "-qc", "joint", head)
        self.stage(incoming)
        tip = self.git("commit-tree", self.git("write-tree"), "-p", b, "-p", a, "-m", "right first")
        self.git("branch", "incoming", tip)
        self.assertCountEqual(self.git("merge-base", "--all", "HEAD", tip).splitlines(), [a, b])
        self.stage(ours)
        self.git("merge", "--no-commit", "incoming", code=1)
        self.assertEqual(self.merge_head.read_text().strip(), tip)

    def test_multiple_bases_use_max_per_key(self):
        # Maxima for the two keys live in different bases. A sum, a minimum or
        # choosing a single base would all produce incorrect allowances.
        self.cross_merge(FIRST * 2 + SECOND, FIRST + SECOND * 2,
                         "// ours\n" + FIRST + SECOND, "// incoming\n" + FIRST * 3 + SECOND * 3)
        self.stage(FIRST * 2 + SECOND * 2)
        self.check()
        self.stage(FIRST * 3 + SECOND * 3)
        self.check("first", "second")

    def test_multiple_bases_only_new_constant_is_blocked(self):
        self.write(".local-tools/architecture.json", json.dumps({
            "source": "src", "severity": {"as-const": "error"}, "scope": {"as-const": "new"}}))
        a = "const STAR_A = 1;\n"
        b = "const STAR_B = 2;\n"
        added = "const STAR_C = 3;\n"
        local = "const STAR_D = 4;\n"
        self.cross_merge(a, b, "// ours\n" + a, "// incoming\n" + a + b + added)
        self.stage(a + added)
        self.check()
        self.stage(a + added + local)
        self.assertEqual(self.findings(("--staged",), 1),
                         [("as-const", ["as-const", PAGE, "STAR_D"], "error")])
        # This one was in one base and on the incoming tip but removed on HEAD.
        self.stage(a + added + b)
        self.assertEqual(self.findings(("--staged",), 1),
                         [("as-const", ["as-const", PAGE, "STAR_B"], "error")])

    def test_multiple_bases_still_stop_explicit_base_and_push(self):
        self.cross_merge("// left\n" + FIRST, SECOND, "// ours\n" + FIRST, "// incoming\n" + SECOND)
        self.stage(FIRST + SECOND)
        self.findings(("--base", "incoming"), 2)
        # Use the same comparison object as the pre-push entry point.
        sys.path.insert(0, str(CHECK.parent))
        try:
            from comparison import Comparison
        finally:
            sys.path.pop(0)
        incoming = self.git("rev-parse", "incoming")
        with self.assertRaises(ValueError):
            Comparison(None, "incoming", incoming, {}).fork(self.root, self.git("rev-parse", "HEAD"))

    def test_invalid_merge_head_stops_staged_only(self):
        tip = self.branch("topic", SECOND)
        tree = self.git("rev-parse", "HEAD^{tree}")
        unrelated = self.git("commit-tree", tree, "-m", "unrelated")
        for body in ("", "topic\n", "0" * len(tip), tree, unrelated,
                     f"{tip}\n\n", f"{tip}\ninvalid\n", f"{tip}\n{tip}\n"):
            with self.subTest(body=body):
                self.merge_head.write_text(body)
                self.findings(("--staged",), 2)
        self.check("first", mode=("--full",))
        self.check(mode=("--base", "HEAD"))

    def test_symlink_to_valid_merge_head_is_rejected(self):
        tip = self.branch("topic", SECOND)
        target = self.merge_head.with_name("other")
        target.write_text(tip + "\n")
        self.merge_head.symlink_to(target)
        self.findings(("--staged",), 2)


if __name__ == "__main__":
    unittest.main()
