"""No GitHub requests. Separate local fixtures share one PR number and one runs folder."""

from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli
from prreview import projects, snapshot
from prreview.core import Problem


def put(folder, name, data):
    f = folder / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(data)
    return f


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="workspace-replay-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        cli.RUNS = self.tmp / "runs"
        config = {
            "demo-lib": {
                "core": ["docs/README.md"],
                "rules": [{"match": "book", "related": ["docs/requirements/book-loans.md"]}],
            },
            "demo-site": {
                "core": ["docs/conventions/Common.md", "docs/conventions/Product.md"],
                "rules": [{"match": "search", "related": ["docs/features/Search.md"]}],
            },
        }
        filename = put(self.tmp, "config.json", json.dumps(config))
        settings = patch.dict(os.environ, {"PR_REVIEW_PROFILES": str(filename)})
        settings.start()
        self.addCleanup(settings.stop)

    def init(self, project, sources):
        cli.REPO = self.tmp / "Projects" / project
        cli.REPO.mkdir(parents=True)
        cli.git("init", "-q")
        cli.git("config", "user.name", "Fixture")
        cli.git("config", "user.email", "fixture@example.invalid")
        cli.git("remote", "add", "origin", "git@github.com:local-unit/" + project + ".git")
        for n, s in sources.items():
            put(cli.REPO, n, s)
        cli.git("add", "--", ".")
        cli.git("commit", "-qm", "a")
        self.project = project

    def run_pr(self, changes):
        for n, s in changes.items():
            put(cli.REPO, n, s)
        cli.git("add", "--", ".")
        cli.git("commit", "-qm", "b")
        meta = dict(
            title="試験",
            number=17,
            body="入力の確認",
            baseRefOid=cli.git("rev-parse", "HEAD~1"),
            headRefOid=cli.git("rev-parse", "HEAD"),
            baseRefName="main",
        )
        stub = put(
            self.tmp,
            "gh",
            "#!/usr/bin/env python3\nimport sys\n"
            f"assert sys.argv[1:6]==['pr','view','17','--repo','local-unit/{self.project}']\n"
            "assert 'comments' not in sys.argv[-1]\nprint(" + repr(json.dumps(meta)) + ")\n",
        )
        stub.chmod(0o700)
        with patch.dict(os.environ, {"PATH": str(self.tmp) + os.pathsep + os.environ["PATH"]}):
            return cli.send("start", "--repo", cli.REPO, "--pr", "17").split()[0]

    def test_same_number_profiles_and_resolution(self):
        self.init(
            "demo-lib",
            {
                "docs/README.md": "Index at head",
                "docs/architecture/application.md": "Guide",
                "docs/requirements/book-loans.md": "Contract",
            },
        )
        m = self.run_pr(
            {
                "packages/app/src/book-loans.ts": "export async function update(db: any){\n await db.runTransaction(async tx => {\n  await tx.get(doc)\n  tx.update(doc, {})\n })\n}\n"
            }
        )
        (cli.REPO / "docs/README.md").write_text("dirty text")
        guide = cli.send("context", m, "guide")
        self.assertIn("Index at head", guide)
        self.assertNotIn("dirty text", guide)
        self.assertIn("book-loans.md", guide)
        self.assertIn("Firestore", cli.send("context", m, "questions"))
        self.init(
            "demo-site",
            {
                "docs/conventions/Common.md": "共通の約束\n" + "使用例\n" * 3500,
                "docs/conventions/Product.md": "Product guide",
                "docs/features/Search.md": "Search manual",
                "web/app/tsconfig.json": json.dumps(
                    {"compilerOptions": {"paths": {"@example/utils/*": ["../../libs/utils/src/*"]}}}
                ),
                "libs/utils/src/search.ts": "export function lookup(){return 0}\n",
                "web/app/src/tester.ts": "import {lookup} from '@example/utils/search'\nexport function request(){return lookup()}\n",
            },
        )
        f = self.run_pr(
            {
                "libs/utils/src/search.ts": "export function lookup(){return 1}\n",
                "firebase/firestore.rules": "// plain fixture\n",
            }
        )
        self.assertNotEqual(m, f)
        guide = cli.send("context", f, "guide")
        self.assertIn("共通の約束", guide)
        self.assertIn("Search.md", guide)
        self.assertIn("--page 2", guide)
        for n in (2, 3):
            self.assertIn(f"--page {n}", guide)
            guide = cli.send("context", f, "guide", "--page", n)
        self.assertIn("Product guide", guide)
        self.assertNotIn("【続きあり。", guide)
        self.assertIn("web/app/src/tester.ts", cli.send("context", f, "units"))
        self.assertIn("plain fixture", cli.send("context", f, "P1"))
        self.assertIn(m, cli.send("sessions", "--repo", "demo-lib"))
        self.assertNotIn(m, cli.send("sessions", "--repo", "demo-site"))
        self.assertIn(f, cli.send("sessions", "--repo", "demo-site"))
        cli.send("finish", m, result=2)
        self.assertNotIn("Firestore", cli.send("status", f))

    def test_named_repo_and_origin_mismatch(self):
        self.init("demo-lib", {"sample.ts": "export const x=0"})
        with patch.object(Path, "home", return_value=self.tmp):
            self.assertEqual(snapshot.project_folder("demo-lib"), cli.REPO.resolve())
            with self.assertRaises(Problem):
                snapshot.project_folder("demo-site")
        with self.assertRaisesRegex(Problem, "origin"):
            snapshot.pr_info(cli.REPO, 1, "demo-site")

    def test_guide_is_version_specific_and_optional(self):
        meta = projects.guide("local-unit/demo-site", self.tmp, ["web/app/a.ts"])
        self.assertEqual(len(meta["missing"]), 2)
        self.assertIn("対象版にない資料", projects.guide_text(meta, self.tmp))
        self.assertIsNone(projects.guide("local-unit/example", self.tmp, []))
        self.assertTrue(snapshot.allowed("firebase/storage.rules"))
        self.assertFalse(snapshot.allowed("other/storage.rules"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
