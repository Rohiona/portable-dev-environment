"""Reversible registration, local storage, and optional project settings."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
import json
import os
import sys

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ROOT))
import install
from prreview import projects
from prreview.core import Problem


class Portable(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="review home ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.bin = self.home / ".local/bin/pr-review"
        self.skill = self.home / ".codex/skills/pr-review"

    def test_links_are_idempotent_and_can_be_migrated(self):
        self.skill.mkdir(parents=True)
        marker = self.skill / "SKILL.md"
        marker.write_text("---\nname: pr-review\n---\nOld text")
        self.bin.parent.mkdir(parents=True)
        self.bin.symlink_to(self.home / "old-cli")
        with self.assertRaises(ValueError):
            install.plan(self.home, ["codex"], False)
        self.assertFalse(self.skill.is_symlink())
        install.connect(self.home, install.plan(self.home, ["codex", "claude"], True))
        self.assertTrue(self.bin.samefile(install.CLI))
        self.assertFalse(self.skill.is_symlink())
        for name in ("SKILL.md", "references", "agents", "scripts"):
            self.assertTrue((self.skill / name).samefile(install.SKILL / name))
        self.assertTrue((self.home / ".claude/skills/pr-review").samefile(install.SKILL))
        self.assertEqual(install.plan(self.home, ["codex", "claude"], False), [])
        saved = list((self.home / ".local/share/pr-review/backups").rglob("SKILL.md"))
        self.assertEqual(len(saved), 1)
        self.assertIn("Old text", saved[0].read_text())

    def test_conflict_and_rollback(self):
        self.skill.mkdir(parents=True)
        (self.skill / "keep").write_text("existing file")
        with self.assertRaises(ValueError):
            install.plan(self.home, ["codex"], True)
        self.assertFalse(self.bin.exists())
        self.bin.parent.mkdir(parents=True)
        self.bin.symlink_to(self.home / "old-cli")
        todo = [(self.bin, install.CLI, True), (self.skill, install.SKILL, False)]
        with self.assertRaises(FileExistsError):
            install.connect(self.home, todo)
        self.assertEqual(self.bin.readlink(), self.home / "old-cli")
        self.assertTrue((self.skill / "keep").exists())

    def test_improvement_reference_is_available_to_both_clients(self):
        install.connect(self.home, install.plan(self.home, ["codex", "claude"], False))
        guide = "references/improvement.md"
        for entry in (self.skill, self.home / ".claude/skills/pr-review"):
            with self.subTest(entry=entry):
                self.assertIn(f"]({guide})", (entry / "SKILL.md").read_text())
                self.assertTrue((entry / guide).samefile(install.SKILL / guide))
                self.assertTrue((entry / guide).read_text().strip())

    def test_profiles_select_only_documents_inside_snapshot(self):
        config = self.home / "projects.json"
        base = self.home / "snapshot"
        (base / "docs").mkdir(parents=True)
        (base / "docs/README.md").write_text("project docs")
        (base / "docs/extra.md").symlink_to(config)
        with patch.dict(os.environ, {"PR_REVIEW_PROFILES": str(config)}):
            with self.assertRaises(Problem):
                projects.guide("sample", base, [])
            config.write_text("{}")
            self.assertEqual(projects.guide("sample", base, [])["core"], ["docs/README.md"])
            config.write_text(json.dumps({"team/sample": {"core": ["docs/extra.md"]}}))
            guide = projects.guide("team/sample", base, [])
            self.assertEqual(guide["missing"], ["docs/extra.md"])
            for value in ("../other.md", "doc.ts", "/tmp/other.md", "docs"):
                config.write_text(json.dumps({"sample": {"core": [value]}}))
                with self.assertRaises(Problem):
                    projects.guide("team/sample", base, [])


if __name__ == "__main__":
    main(verbosity=2)
