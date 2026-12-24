"""Compare direct database calls in synthetic working files, Git indexes and push tips."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL = Path(__file__).resolve().parents[1]
CHECK = SKILL / "scripts/check.py"
PUSH = SKILL / "hooks/pre_push.py"
POLICY = {
    "source": "src",
    "layers": {
        "view": ["view", "store/repository"],
        "store/repository": ["store/repository", "store/kysely", "store/drizzle"],
        "store/drizzle": ["store/drizzle"],
        "store/kysely": ["store/kysely"],
    },
}
PAGE = "src/view/example.ts"
IMPORT = "import k from '../store/kysely/index.ts';\n"
SELECT = "db.selectFrom('stars').selectAll().execute()"
GET = f"export const GET = route(async () => k.query(db => {SELECT}));\n"
POST = f"export const POST = route(async () => k.query(db => {SELECT}));\n"
POST_KEY = ["db-operation", PAGE, "SELECT", "stars"]


class DatabaseGitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name).resolve()
        self.home = directory / "home"
        self.root = directory / "repo"
        self.home.mkdir()
        self.root.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CODEX_", "CLAUDE"))}
        self.env.update(HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-q", "-b", "trunk", "--template=")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.write(".local-tools/architecture.json", json.dumps(POLICY))
        self.write("src/store/kysely/index.ts", "export default {};\n")
        self.write(PAGE, IMPORT + GET)
        self.git("add", "src")
        self.git("commit", "-qm", "Existing GET handler")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env, text=True).strip()

    def write(self, path, body):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(body, encoding="utf-8")

    def check(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, "-B", str(CHECK), *args], cwd=self.root, env=self.env,
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout.strip()

    def findings(self, *args, code=1):
        return json.loads(self.check(*args, "--json", code=code))

    def test_new_handler_reuses_existing_import(self):
        self.write(PAGE, IMPORT + GET + POST)
        rows = self.findings("--base", "HEAD")
        self.assertEqual([(r["severity"], r["key"]) for r in rows], [("error", POST_KEY)])
        self.assertEqual(rows[0]["owner"], "POST")
        self.assertIn("POST", rows[0]["message"])

    def test_move_between_handlers_within_one_file_is_neutral(self):
        self.write(PAGE, IMPORT + POST)
        self.assertEqual(self.findings("--base", "HEAD", code=0), [])
        self.git("add", PAGE)
        self.assertEqual(self.findings("--staged", code=0), [])

    def test_join_on_existing_query(self):
        self.write(PAGE, IMPORT + GET.replace(".selectAll()", ".leftJoin('moons as m', 'm.id', 'id').selectAll()"))
        rows = self.findings("--base", "HEAD")
        self.assertEqual([r["key"] for r in rows], [["db-operation", PAGE, "JOIN", "moons"]])

    def test_equal_counts_do_not_hide_replacements(self):
        for replacement, identity in [
            (GET.replace("stars", "moons"), ["SELECT", "moons"]),
            (GET.replace(SELECT, "db.deleteFrom('stars').execute()"), ["DELETE", "stars"]),
        ]:
            with self.subTest(identity=identity):
                self.write(PAGE, IMPORT + replacement)
                rows = self.findings("--base", "HEAD")
                self.assertEqual([r["key"] for r in rows], [["db-operation", PAGE, *identity]])

    def test_line_moves_are_ignored(self):
        self.write(PAGE, IMPORT + "\n// moved down\n" + GET)
        self.assertEqual(self.findings("--base", "HEAD", code=0), [])

    def test_duplicate_operations_only_report_excess(self):
        self.write(PAGE, IMPORT + "export const GET = route(async () => k.query(async db => {\n"
                   + f"  await {SELECT};\n" * 3 + "}));\n")
        rows = self.findings("--base", "HEAD")
        key = ["db-operation", PAGE, "SELECT", "stars"]
        self.assertEqual([(r["line"], r["key"]) for r in rows], [(4, key), (5, key)])

    def test_staged_uses_only_the_index(self):
        self.write(PAGE, IMPORT + GET + POST)
        self.git("add", PAGE)
        self.write(PAGE, IMPORT + GET)
        self.assertEqual([r["key"] for r in self.findings("--staged")], [POST_KEY])
        self.git("add", PAGE)
        self.write(PAGE, IMPORT + GET + POST)
        self.assertEqual(self.findings("--staged", code=0), [])

    def test_shared_push_compares_each_tip_to_its_own_fork(self):
        # Both tips independently introduce the same operation after their fork.
        self.git("switch", "-qc", "topic")
        self.write(PAGE, IMPORT + GET + POST)
        self.git("commit", "-qam", "Add POST on topic")
        topic = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "trunk")
        self.write(PAGE, IMPORT + GET + POST + "// independent change\n")
        self.git("commit", "-qam", "Add POST on trunk")
        trunk = self.git("rev-parse", "HEAD")
        ref = "refs/remotes/upstream/trunk"
        self.git("update-ref", ref, trunk)

        folder = Path(self.check("--profile-dir"))
        self.assertEqual(folder.parent, self.home / ".config/architecture-check")
        folder.mkdir(parents=True)
        (folder / "architecture.json").write_text(json.dumps(POLICY))
        comparison = self.home / ".config/architecture-check-git" / folder.name / "comparison.json"
        comparison.parent.mkdir(parents=True)
        comparison.write_text(json.dumps({"baseRef": ref, "exceptions": []}))
        comparison.chmod(0o400)

        self.assertEqual(self.findings("--require-shared", code=0), [])
        # The checked-out commit must differ from both proposed tips, even when
        # the fork used for each comparison is correct.
        self.git("switch", "-qc", "local")
        self.write(PAGE, IMPORT + GET)
        self.git("commit", "-qam", "Remove POST on current branch")
        zero = "0" * len(trunk)
        updates = (f"refs/heads/trunk {trunk} refs/heads/trunk {zero}\n"
                   f"refs/heads/topic {topic} refs/heads/proposed {zero}\n")
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(PUSH), "--require-shared"],
            input=updates, cwd=self.root, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refs/heads/proposed", result.stderr)
        self.assertNotIn("refs/heads/trunk", result.stderr)
        self.assertEqual(result.stderr.count("[error/db-operation]"), 1)
        self.git("switch", "-q", "topic")
        self.assertEqual([r["key"] for r in self.findings("--require-shared")], [POST_KEY])

    def test_warn_and_off_overrides(self):
        self.write(PAGE, IMPORT + GET + POST)
        for level, expected in [("warn", [("warn", POST_KEY)]), ("off", [])]:
            with self.subTest(level=level):
                policy = POLICY | {"severity": {"db-operation": level}}
                self.write(".local-tools/architecture.json", json.dumps(policy))
                rows = self.findings("--base", "HEAD", code=0)
                self.assertEqual([(r["severity"], r["key"]) for r in rows], expected)

    def test_all_scope_keeps_the_old_operation(self):
        self.write(".local-tools/architecture.json", json.dumps(POLICY | {"scope": {"db-operation": "all"}}))
        rows = self.findings("--base", "HEAD")
        self.assertEqual([r["key"] for r in rows], [["db-operation", PAGE, "SELECT", "stars"]])

    def test_new_export_and_external_import_are_independent(self):
        self.write("src/store/repository/sky.ts", "export {default as conn} from '../kysely/index.ts';")
        self.write(PAGE, IMPORT + GET + "import type {Kysely} from 'kysely';\n")
        rows = self.findings("--base", "HEAD")
        self.assertCountEqual([r["rule"] for r in rows], ["db-export", "db-package"])
