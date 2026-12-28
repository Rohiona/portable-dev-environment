"""Two synthetic snapshots and a separate, disposable profile registration."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from prreview import architecture

CHECK = ROOT.parent / "architecture-check"
with_dependencies = unittest.skipUnless(
    all((CHECK / "node_modules" / name / "package.json").is_file() for name in ("typescript", "yaml")),
    "optional architecture-check dependencies",
)
CONFIG = {
    "source": "src",
    "layers": {"ui": ["ui"], "db": ["db"]},
    "severity": {"as-const": "warn"},
    "scope": {"dependency": "all", "as-const": "new"},
}


class Architecture(unittest.TestCase):
    def test_missing_checker(self):
        with patch.object(architecture, "CHECK", ROOT / "absent"):
            data = architecture.analyze(ROOT, {}, project_root=ROOT)
        self.assertEqual(data["status"], "unavailable")
        self.assertTrue(data["warnings"])
        self.assertFalse(data["issues"])


@unittest.skipUnless((CHECK / "scripts/check.py").is_file(), "optional architecture-check")
class Comparison(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.project = self.home / "project"
        self.root = self.home / "input"
        self.root.mkdir()
        # A version manager may use HOME to locate its runtime. Resolve the tool first.
        node = subprocess.check_output(["node", "-p", "process.execPath"], text=True).strip()
        env = patch.dict(os.environ, HOME=str(self.home), PATH=f"{Path(node).parent}:{os.environ['PATH']}",
                         GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        env.start()
        self.addCleanup(env.stop)
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.profile = Path(subprocess.check_output(
            [sys.executable, "-B", CHECK / "scripts/check.py", self.project, "--profile-dir"],
            text=True,
        ).strip())
        self.assertTrue(self.profile.is_relative_to(self.home))
        self.meta = {"base": "a" * 40, "head": "b" * 40}

    def register(self, policy=CONFIG):
        self.profile.mkdir(parents=True, exist_ok=True)
        (self.profile / "architecture.json").write_text(json.dumps(policy))

    def snapshots(self, before, after):
        self.meta["changed"] = sorted(
            name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
        )
        self.tracked = {"before": set(before), "repo": set(after)}
        index, inventory = {}, {}
        for side, files, commit in (("before", before, "base"), ("repo", after, "head")):
            index[side] = {}
            (self.root / side).mkdir()
            for name, text in files.items():
                file = self.root / side / name
                file.parent.mkdir(parents=True, exist_ok=True)
                raw = text.encode()
                file.write_bytes(raw)
                index[side][name] = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
            inventory[side] = dict(commit=self.meta[commit], tree=dict(total=len(files), collected=len(files)))
        (self.root / "tree-id.json").write_text(json.dumps(index))
        (self.root / "inventory.json").write_text(json.dumps(inventory))

    def analyze(self):
        return architecture.analyze(self.root, self.meta, project_root=self.project, tracked=self.tracked)

    def test_unregistered_ignores_project_and_snapshot_configs(self):
        self.snapshots({}, {".local-tools/architecture.json": json.dumps(CONFIG)})
        (self.project / ".local-tools").mkdir()
        (self.project / ".local-tools/architecture.json").write_text(json.dumps(CONFIG))
        self.assertEqual(self.analyze()["status"], "unregistered")
        self.profile.mkdir(parents=True)
        (self.profile / "architecture.json").symlink_to(self.project / ".local-tools/architecture.json")
        self.assertEqual(self.analyze()["status"], "error")

    @with_dependencies
    def test_multiset_uses_both_commits_and_never_runs_project_code(self):
        self.register()
        (self.profile / "architecture-baseline.json").write_text("unused")
        other = self.home / ".config/architecture-check-git" / self.profile.name
        other.mkdir(parents=True)
        (other / "comparison.json").write_text("unrelated remote branch")
        (self.project / "src").mkdir()
        (self.project / "src/dirty.ts").write_text("not valid =")
        marker = self.home / "should-not-run"
        poison = f'require("node:fs").writeFileSync({json.dumps(str(marker))}, "ran");'
        edge = 'import "../db/cache.ts";\n'
        name = "src/ui/main.ts"
        before = {name: edge + "const OLD = 1;", "src/db/cache.ts": "", "src/ui/index.js": poison}
        self.snapshots(before, {**before, name: "\n" + edge * 3 + "const OLD = 2;\nconst FRESH = 4;"})
        data = self.analyze()
        self.assertEqual(data["status"], "checked", data)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["exceptions"], "not-applied")
        self.assertEqual(data["layers"], 2)
        self.assertEqual(data["coverage"]["repo"]["files"], 3)
        self.assertEqual(data["coverage"]["before"]["changed"], 1)
        self.assertEqual(data["coverage"]["before"]["by_rule"], {"dependency": 1, "as-const": 1})
        self.assertEqual(data["coverage"]["repo"]["findings"], 5)
        self.assertEqual(
            [(i["rule"], i["file"], i["line"], i["severity"]) for i in data["issues"]],
            [("dependency", name, 3, "error"), ("dependency", name, 4, "error"),
             ("as-const", name, 6, "warn")],
        )
        self.assertFalse(marker.exists())
        self.assertNotIn(str(self.home), json.dumps(data))
        self.assertEqual((other / "comparison.json").read_text(), "unrelated remote branch")
        self.assertEqual((self.profile / "architecture-baseline.json").read_text(), "unused")

    @with_dependencies
    def test_unchanged_importer_uses_each_snapshots_aliases(self):
        self.register()
        before = {"src/ui/main.ts": 'import "@/cache";', "src/ui/cache.ts": "",
                  "src/db/cache.ts": "", "tsconfig.json": '{"compilerOptions":{"paths":{"@/*":["src/ui/*"]}}}'}
        self.snapshots(before, {**before, "tsconfig.json": before["tsconfig.json"].replace("ui", "db")})
        data = self.analyze()
        self.assertEqual([i["key"] for i in data["issues"]],
                         [["dependency", "src/ui/main.ts", "db/cache.ts"]], data)
        self.assertEqual(data["coverage"]["repo"]["changed"], 0)

    @with_dependencies
    def test_new_source_and_filtered_peer(self):
        self.register({"source": "src", "severity": {"as-const": "error"}})
        name = "src/add.ts"
        self.snapshots({}, {name: "const NEW = 1;"})
        data = self.analyze()
        self.assertEqual([i["file"] for i in data["issues"]], [name], data)
        self.assertEqual(data["coverage"]["before"]["missingSources"], ["src"])
        self.tracked["before"].add(name)
        data = self.analyze()
        self.assertNotEqual(data["status"], "checked")
        self.assertTrue(data["warnings"])
        self.assertEqual(data["issues"], [])

    @with_dependencies
    def test_untrusted_or_missing_material(self):
        self.register()
        self.snapshots({"src/ui/x.ts": ""}, {"src/ui/x.ts": "const A = 1;"})
        (self.root / "before/src/ui/x.ts").write_text("const B = 1;")
        data = self.analyze()
        self.assertEqual(data["status"], "error", data)
        self.assertEqual(data["issues"], [])
        self.assertTrue(data["warnings"])
        (self.root / "before/src/ui/x.ts").write_text("")
        (self.root / "before/node_modules").symlink_to(self.project)
        self.assertEqual(self.analyze()["status"], "error")
        (self.root / "before/node_modules").unlink()
        self.meta["base"] = self.meta["head"]
        self.assertEqual(self.analyze()["status"], "error")

    @with_dependencies
    def test_missing_asset_is_not_an_extension_violation(self):
        self.register()
        self.snapshots({}, {"src/ui/main.ts": 'import "./image.svg";\nimport "./other";'})
        self.tracked["repo"].add("src/ui/image.svg")
        data = self.analyze()
        self.assertEqual(data["status"], "partial", data)
        self.assertEqual([i["key"][-1] for i in data["issues"]], ["./other"])
        self.assertNotIn("image.svg", json.dumps(data))

    @with_dependencies
    def test_missing_config_does_not_invent_a_delta(self):
        self.register()
        self.snapshots({}, {"src/ui/main.ts": 'import "../db/use.ts";\nconst N = 1;', "src/db/use.ts": ""})
        self.tracked["before"].add("tsconfig.json")
        data = self.analyze()
        self.assertEqual(data["status"], "partial")
        self.assertEqual([i["rule"] for i in data["issues"]], ["as-const"])

    @with_dependencies
    def test_cannot_use_local_dependencies_for_an_unresolved_config(self):
        self.register()
        config = self.project / "node_modules/tools/tsconfig.json"
        config.parent.mkdir(parents=True)
        config.write_text("{}")
        self.snapshots({"src/ui/a.ts": ""}, {
            "src/ui/a.ts": "const N = 1;",
            "tsconfig.json": '{"extends":"./node_modules/tools/tsconfig.json"}',
        })
        data = self.analyze()
        self.assertEqual(data["status"], "error")
        self.assertTrue(data["warnings"])
        self.assertEqual(data["issues"], [])
        self.assertNotIn("tools/tsconfig", json.dumps(data))


if __name__ == "__main__":
    unittest.main(verbosity=2)
