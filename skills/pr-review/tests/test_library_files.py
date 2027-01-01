"""Local Git fixtures only. No installer, registry or dependency runtime."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import library_files as library
from prreview.core import Problem

NAME = "@fixture/box"
VERSION = "1.2.3"
SOURCE = "apps/one/src/panel.ts"
PACKAGE = "node_modules/" + NAME


def lock(version=3, **records):
    return dict(lockfileVersion=version, packages={"": {}, PACKAGE: {"version": VERSION}, **records})


class LibraryFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="review library ")
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        self.git("init", "-q")
        self.write(SOURCE, 'import type { Value } from "@fixture/box";\n')
        self.write("package-lock.json", lock())
        self.commit()
        self.install()

    def git(self, *args):
        return subprocess.run(
            library.snapshot.git_cmd(self.repo, "-c", "user.name=Fixture",
                                     "-c", "user.email=example@example.invalid", *args),
            check=True, text=True, capture_output=True,
            env=dict(library.snapshot.git_env(), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"),
        ).stdout.strip()

    def write(self, path, value):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, dict):
            value = json.dumps(value)
        file.write_text(value, encoding="utf8")
        return file

    def commit(self):
        self.git("add", "--", "apps", "package-lock.json")
        self.git("commit", "-qm", "offline fixture")
        self.sha = self.git("rev-parse", "HEAD")

    def install(self, location=PACKAGE, **fields):
        self.write(location + "/package.json", {"name": NAME, "version": VERSION, **fields})
        self.write(location + "/index.d.ts", "export type Value = number;\n")

    def resolve(self, module=NAME, consumer=SOURCE):
        return library.resolve(self.repo, self.sha, consumer, module)

    def test_types_package_must_also_be_locked_and_installed(self):
        location = "node_modules/@types/fixture__box"
        (self.repo / PACKAGE / "index.d.ts").unlink()
        self.install(location, version="3.0.0", name="@types/fixture__box")
        with self.assertRaises(Problem):
            self.resolve()
        self.write("package-lock.json", lock(**{location: {"version": "3.0.0"}}))
        self.commit()
        result = self.resolve()
        self.assertEqual(result["types"], {"name": "@types/fixture__box", "version": "3.0.0"})
        self.assertEqual(result["version"], VERSION)
        self.install(location, version="3.0.1", name="@types/fixture__box")
        with self.assertRaises(Problem):
            self.resolve()
        self.install(location, version="3.0.0", name="@types/fixture__box")
        self.install(types="missing.d.ts")
        with self.assertRaises(Problem):
            self.resolve()

    def test_pinned_commit_and_bounded_reads(self):
        self.write("package-lock.json", "uncommitted")
        self.write(PACKAGE + "/unused.d.ts", "not part of the entry")
        self.write(PACKAGE + "/index.js", "throw new Error()")
        with patch.object(library.batch, "_content", wraps=library.batch._content) as read:
            result = self.resolve()
        self.assertEqual([call.args[1] for call in read.call_args_list], ["package.json", "index.d.ts"])
        self.assertEqual(result, dict(name=NAME, version=VERSION, lock="package-lock.json",
                                      entry="index.d.ts", files={"index.d.ts": "export type Value = number;\n"}))
        self.commit()
        with self.assertRaisesRegex(Problem, "ロック形式"):
            self.resolve()

    def test_reachable_only_with_cycles_and_multiple_formats(self):
        self.install(exports={".": {"types": "./esm/index.d.mts", "default": "./unused.js"}})
        self.write(PACKAGE + "/esm/index.d.mts", """
            /// <reference path="../shared/global.d.ts" />
            export * from "./value.mjs";
            import legacy = require('../legacy.cjs');
            type ViaImport = import('../shared').Value;
            export * from '@another/dependency';
            /* export * from './missing'; */
            // import "./missing";
            type Example = "export * from './missing'";
        """)
        self.write(PACKAGE + "/esm/value.d.mts", "export * from '../shared/index.js';")
        self.write(PACKAGE + "/shared/index.d.ts", "export * from '../esm/index.mjs';")
        self.write(PACKAGE + "/legacy.d.cts", "import './shared/global';")
        self.write(PACKAGE + "/shared/global.d.ts", "export type Value = string;")
        result = self.resolve()
        self.assertEqual(result["entry"], "esm/index.d.mts")
        self.assertEqual(set(result["files"]), {"esm/index.d.mts", "esm/value.d.mts", "legacy.d.cts",
                                                "shared/index.d.ts", "shared/global.d.ts"})

    def test_entry_points_and_public_subpaths(self):
        self.write("apps/one/src/panel.cts", "")
        self.commit()
        for field, target in [("types", "build/a.d.ts"), ("typings", "./build/a.d.ts"), ("main", "build/a.js")]:
            with self.subTest(field=field):
                self.install(**{field: target})
                self.write(PACKAGE + "/build/a.d.ts", "export type Value = unknown;")
                self.assertEqual(self.resolve()["entry"], "build/a.d.ts")
        self.assertEqual(self.resolve(NAME + "/build/a")["entry"], "build/a.d.ts")
        self.install(exports={
            ".": {"import": {"types": "./esm.d.mts"}, "require": "./common.cjs"},
            "./part": {"default": "./build/a.js"}, "./part/*": "./build/*.js", "./blocked": None,
        })
        self.write(PACKAGE + "/esm.d.mts", "export {};")
        self.write(PACKAGE + "/common.d.cts", "export {};")
        self.assertEqual(self.resolve()["entry"], "esm.d.mts")
        self.assertEqual(self.resolve(consumer="apps/one/src/panel.cts")["entry"], "common.d.cts")
        for suffix in ("/part", "/part/a"):
            self.assertEqual(self.resolve(NAME + suffix)["entry"], "build/a.d.ts")
        for suffix in ("/build/a", "/blocked"):
            with self.assertRaisesRegex(Problem, "exports"):
                self.resolve(NAME + suffix)

    def test_js_only_export_with_separate_declarations(self):
        location = "node_modules/fixture-box"
        self.write("package-lock.json", lock(**{location: {"version": VERSION}}))
        self.commit()
        self.install(location, name="fixture-box", exports={".": "./lib/index.js", "./part": "./lib/a.js"},
                     types="./definitions/api.d.ts")
        self.write(location + "/definitions/api.d.ts", "export * from './detail/';")
        self.write(location + "/definitions/detail/index.d.ts", "export interface Value {}")
        data = self.resolve("fixture-box")
        self.assertEqual(data["entry"], "definitions/api.d.ts")
        self.assertEqual(set(data["files"]), {"definitions/api.d.ts", "definitions/detail/index.d.ts"})
        with self.assertRaisesRegex(Problem, "型宣言"):
            self.resolve("fixture-box/part")

    def test_inner_lock_and_workspace_location(self):
        inner = "apps/npm-shrinkwrap.json"
        self.write(inner, lock(2, **{"one/" + PACKAGE: {"version": "2.0.0-beta.1"}}))
        self.commit()
        with self.assertRaisesRegex(Problem, "導入"):
            self.resolve()
        self.install("apps/one/" + PACKAGE, version="2.0.0-beta.1")
        result = self.resolve()
        self.assertEqual((result["lock"], result["version"]), (inner, "2.0.0-beta.1"))
        self.install("apps/one/src/" + PACKAGE, version="2.0.0-beta.1")
        with self.assertRaisesRegex(Problem, "配置"):
            self.resolve()

    def test_bad_inner_lock_never_falls_back(self):
        path = "apps/one/package-lock.json"
        for data in [lock(1), lock(**{PACKAGE: {"version": "^1.2.3"}}),
                     lock(**{PACKAGE: {"version": VERSION, "link": True}}),
                     lock(**{PACKAGE: {"version": VERSION, "resolved": "file:elsewhere"}}),
                     lock(**{PACKAGE: {"version": VERSION, "name": "elsewhere"}}),
                     '{"lockfileVersion":3,"packages":{},"packages":{}}']:
            with self.subTest(data=data):
                self.write(path, data)
                self.commit()
                with self.assertRaises(Problem):
                    self.resolve()
        (self.repo / path).unlink()
        (self.repo / path).symlink_to("../../package-lock.json")
        self.commit()
        with self.assertRaisesRegex(Problem, "通常ファイル"):
            self.resolve()
        self.write("apps/one/yarn.lock", "")
        self.commit()
        with self.assertRaisesRegex(Problem, "複数"):
            self.resolve()

    def test_untrusted_paths_and_versions(self):
        for module in ("", "@fixture", "../pkg", "/pkg", "node:fs", "a\\b", NAME + "/../evil",
                       NAME + "/node_modules/foo", NAME + "/%2e%2e", NAME + "//doc"):
            with self.subTest(module=module), self.assertRaises(Problem):
                self.resolve(module)
        for path in ("../a.ts", "/a.ts", "missing.ts", "node_modules/demo/index.ts"):
            with self.subTest(path=path), self.assertRaises(Problem):
                self.resolve(consumer=path)
        for sha in ("HEAD", "--help", "a" * 40):
            with self.assertRaises(Problem):
                library.resolve(self.repo, sha, SOURCE, NAME)
        with self.assertRaises(Problem):
            library.resolve(self.repo / "apps", self.sha, SOURCE, NAME)
        for fields in ({"version": "1.2.4"}, {"name": "other"}, {"types": "../escape.d.ts"},
                       {"types": "./node_modules/other/index.d.ts"}, {"main": "only.js"}):
            self.install(**fields)
            with self.subTest(fields=fields), self.assertRaises(Problem):
                self.resolve()

    def test_links_at_every_depth_and_sensitive_data(self):
        target = self.write("elsewhere/types.d.ts", "export type Value = number;")
        for path in (PACKAGE + "/index.d.ts", PACKAGE + "/package.json", PACKAGE, "node_modules/@fixture",
                     "node_modules"):
            with self.subTest(path=path):
                file = self.repo / path
                real = file.rename(file.with_name("original"))
                file.symlink_to(real)
                with self.assertRaisesRegex(Problem, "リンク"):
                    self.resolve()
                file.unlink()
                real.rename(file)
        declaration = self.repo / PACKAGE / "index.d.ts"
        declaration.unlink()
        os.link(target, declaration)
        with self.assertRaises(Problem):
            self.resolve()
        declaration.unlink()
        for unsafe in ['export * from "../outside";', 'export * from "./missing";',
                       'export * from "./node_modules/hidden";', "binary\0text", "ghp_" + "a" * 35]:
            self.write(declaration, unsafe)
            with self.assertRaises(Problem) as captured:
                self.resolve()
            self.assertNotIn(unsafe, str(captured.exception))

    def test_read_limits(self):
        self.write(PACKAGE + "/index.d.ts", "export * from './other';")
        self.write(PACKAGE + "/other.d.ts", "export type Value = number;")
        for module, limit in ((library, "MAX_FILES"), (library, "MAX_TOTAL"),
                              (library, "MAX_REFERENCES"), (library.batch, "MAX_FILE"),
                              (library.react_locks, "MAX_LOCK")):
            with self.subTest(limit=limit), patch.object(module, limit, 0), self.assertRaises(Problem):
                self.resolve()


if __name__ == "__main__":
    unittest.main()
