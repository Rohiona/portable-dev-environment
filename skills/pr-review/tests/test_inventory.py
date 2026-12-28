"""Two synthetic Git trees. No checkout, commit, project configuration or network."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import snapshot


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.git_dir = Path(tmp.name)
        self.root = self.git_dir / "input"
        home = patch.dict(os.environ, HOME=tmp.name, XDG_CONFIG_HOME=tmp.name)
        home.start()
        self.addCleanup(home.stop)
        self.git("init", "--bare", "--quiet", "--template=")

    def git(self, *args, data=None):
        return (
            subprocess.run(
                snapshot.git_cmd(self.git_dir, *args),
                input=data,
                capture_output=True,
                check=True,
                env=snapshot.git_env(),
            )
            .stdout.strip()
            .decode()
        )

    def tree(self, files):
        rows = []
        for name, value in files.items():
            mode, data = value if isinstance(value, tuple) else ("100644", value)
            oid = self.git("hash-object", "-w", "--stdin", data=data)
            rows.append(f"{mode} {oid}\t{name}\0")
        self.git("read-tree", "--empty")
        self.git("update-index", "-z", "--index-info", data="".join(rows).encode())
        return self.git("write-tree")

    def collect(self, before, after):
        a, b = self.tree(before), self.tree(after)
        meta = snapshot.snapshot(self.git_dir, dict(base=a, head=b, description=""), self.root)
        inventory = json.loads((self.root / "inventory.json").read_text())
        self.assertEqual((inventory["before"]["commit"], inventory["repo"]["commit"]), (a, b))
        self.assertNotIn("inventory", meta)
        self.assertNotIn("dependencies", meta)
        return meta, inventory, json.loads((self.root / "tree-id.json").read_text())

    def test_build_only_and_unchanged_dependencies(self):
        common = {
            "src/app.ts": b"export const version = 1",
            "package.json": b"{}",
            "package-lock.json": b"omitted",
        }
        meta, data, ids = self.collect(
            {**common, "ci/web.Dockerfile": b"FROM scratch", "Makefile": b"all:"},
            {
                **common,
                "ci/Dockerfile.prod": b"FROM scratch",
                "Makefile": b"test:",
                "api/Containerfile": b"FROM scratch",
                "ci/buildspec-test.yml": b"version: 0.2",
                "worker/esbuild.config.ts": b"export default {};",
            },
        )
        self.assertEqual(meta["excluded"], 0)
        self.assertEqual(data["changes"], dict(total=6, included=6, excluded=0, ambiguous=0))
        for side, count in (("before", 2), ("repo", 5)):
            record = data[side]
            self.assertEqual(
                record["build"], dict(total=count + 1, collected=count + 1, excluded={})
            )
            self.assertIn("package.json", record["entries"])
            self.assertEqual(record["changed"], dict(total=count, collected=count, excluded={}))
            self.assertEqual(
                record["tree"], dict(total=count + 3, collected=count + 2, excluded={"lock": 1})
            )
            self.assertEqual(set(ids[side]), {*record["entries"], "src/app.ts", "package.json"})
            for name, oid in ids[side].items():
                self.assertEqual(oid, self.git("rev-parse", f"{record['commit']}:{name}"))
            self.assertEqual(record["dependencies"]["package.json"], ids[side]["package.json"])
            self.assertFalse((self.root / side / "package-lock.json").exists())
        self.assertIn("3/3 → 6/6", snapshot.inventory_overview(self.root))
        report = snapshot.inventory_report(self.root)
        for name in (
            "before/ci/web.Dockerfile",
            "repo/ci/Dockerfile.prod",
            "repo/ci/buildspec-test.yml",
        ):
            self.assertIn(name, report)

    def test_no_text_gives_reasons_without_paths(self):
        with self.assertRaisesRegex(snapshot.Problem, "ロックファイル") as cm:
            self.collect({}, {"app/yarn.lock": b"excluded"})
        self.assertNotIn("app/yarn.lock", str(cm.exception))

    def test_lock_ids_and_exclusions_on_each_side(self):
        old = {"x.go": b"old", "api/yarn.lock": b"old lock body", "old/package-lock.json": b"old"}
        new = {"x.go": b"new", "api/yarn.lock": b"new lock body", "new/pnpm-lock.yaml": b"new"}
        with patch.object(snapshot, "_read_blob", wraps=snapshot._read_blob) as read:
            meta, data, ids = self.collect(old, new)
        self.assertEqual(
            [call.args[1].decode() for call in read.call_args_list],
            [ids["before"]["x.go"], ids["repo"]["x.go"]],
        )
        self.assertEqual((meta["changed"], meta["excluded"]), (["x.go"], 3))
        self.assertEqual(data["changes"]["total"], 4)
        report = snapshot.inventory_report(self.root)
        for side, names in (("before", old), ("repo", new)):
            record = data[side]
            self.assertEqual(record["changed"]["excluded"], {"lock": 2})
            self.assertEqual(record["build"]["total"], 0)
            self.assertEqual(set(ids[side]), {"x.go"})
            self.assertEqual(set(record["dependencies"]), names.keys() - {"x.go"})
            for name, oid in record["dependencies"].items():
                self.assertEqual(oid, self.git("rev-parse", f"{record['commit']}:{name}"))
                self.assertIn(oid, report)
                self.assertFalse((self.root / side / name).exists())
        self.assertIn("ビルド入口　該当なし", report)
        self.assertNotIn("lock body", report)
        self.assertNotIn("lock body", (self.root / "diff.patch").read_text())

    def test_protected_paths_and_unreadable_build_files_are_counts_only(self):
        secret = "AKIA" + "Z" * 16
        hidden = {
            "hidden/Dockerfile": secret.encode(),
            "another/Makefile": b"clean",
            ".aws/not-public/package-lock.json": b"hidden",
            "credentials-not-public.json": b"hidden",
            "Dockerfile.secret": b"hidden",
            f"{secret}/yarn.lock": b"hidden",
            "vendor/not-public/Makefile": b"ignored",
            "unsafe\nname.ts": b"ignored",
            "bad/Dockerfile": b"a\0b",
            "bad/Makefile": b"\xff",
            "big/Containerfile": b"x" * (snapshot.MAX_FILE + 1),
            "symlink/Dockerfile": ("120000", b"main.ts"),
            "link/yarn.lock": ("120000", b"main.ts"),
            "unsupported.xyz": b"ignored",
        }
        meta, data, ids = self.collect(
            {"main.ts": b"old", "hidden/Dockerfile": b"clean", "another/Makefile": secret.encode()},
            {"main.ts": b"new", **hidden},
        )
        self.assertEqual(meta["changed"], ["main.ts"])
        self.assertEqual(data["before"]["tree"]["excluded"], {"peer": 1, "sensitive": 1})
        self.assertEqual(
            data["repo"]["tree"]["excluded"],
            dict(
                sensitive=1,
                peer=1,
                protected=4,
                generated=1,
                unsafe=1,
                binary=1,
                encoding=1,
                large=1,
                mode=2,
                unsupported=1,
            ),
        )
        self.assertEqual(data["repo"]["build"]["total"], 8)
        self.assertEqual(data["repo"]["build"]["collected"], 0)
        for side in ("before", "repo"):
            self.assertEqual(set(ids[side]), {"main.ts"})
            self.assertEqual(data[side]["dependencies"], {})
            self.assertEqual(data[side]["entries"], [])
        self.assertFalse((self.root / "before/hidden").exists())
        self.assertFalse((self.root / "repo/another").exists())
        outputs = [snapshot.inventory_report(self.root), snapshot.inventory_overview(self.root)]
        outputs.extend(f.read_text() for f in self.root.rglob("*") if f.is_file())
        for name in (*hidden, secret, "not-public"):
            self.assertNotIn(name, "\n".join(outputs))
        self.assertIn("機密値の疑い", outputs[0])

    def test_ambiguous_patch_and_build_name_limits(self):
        meta, data, _ = self.collect(
            {"Dockerfile": b"old"},
            {"Dockerfile/credentials-hidden.json": b"hidden", "main.ts": b"new"},
        )
        self.assertEqual(meta["changed"], ["main.ts"])
        self.assertEqual(data["changes"], dict(total=3, included=1, excluded=2, ambiguous=1))
        self.assertNotIn("credentials-hidden", snapshot.inventory_report(self.root))
        for name in (
            "Dockerfile",
            "api.Dockerfile",
            "Dockerfile.ci.dev",
            "Containerfile-test",
            "buildspec",
            "GNUmakefile",
            "Makefile.ci",
            "ci/Jenkinsfile",
        ):
            self.assertTrue(snapshot.allowed(name), name)
        for name in (
            "../Dockerfile",
            "Dockerfile.env.dev",
            "Dockerfile.key",
            ".ssh/Makefile",
            "service-account-x.json/Dockerfile",
            "build/Makefile",
            "unrelated",
            "Dockerfiles",
        ):
            self.assertFalse(snapshot.allowed(name), name)

    def test_tree_size_limit_is_independent_and_enforced(self):
        with patch.object(snapshot, "MAX_TREE", 4):
            self.collect({"Makefile": b"test"}, {"Makefile": b"test", "x.ts": b""})
            self.root = self.git_dir / "too-big"
            with self.assertRaisesRegex(snapshot.Problem, "上限"):
                self.collect({"Makefile": b"test"}, {"Makefile": b"test", "x.ts": b"x"})

    def test_legacy_snapshot(self):
        self.assertIn("記録なし", snapshot.inventory_report(self.root))
        self.assertIn("記録なし", snapshot.inventory_overview(self.root))


if __name__ == "__main__":
    unittest.main()
