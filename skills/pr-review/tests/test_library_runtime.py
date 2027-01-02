"""Local lock and installed-code fixtures. No dependency code is executed."""

import json
import os
import unittest
from unittest.mock import patch

import test_library_files as fixtures
from prreview import library_runtime as runtime
from prreview.core import Problem


class Runtime(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.LibraryFiles()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.write("index.js", "throw Error('not executable')")

    def write(self, name, text):
        return self.f.write(fixtures.PACKAGE + "/" + name, text)

    def resolve(self, suffix="", commonjs=False):
        return runtime.resolve(self.f.repo, self.f.sha, fixtures.SOURCE, fixtures.NAME + suffix,
                               commonjs=commonjs)

    def test_match_each_runtime_to_its_own_map(self):
        self.f.install(types="index.d.ts", module="dist/module.js", main="dist/bundle.cjs")
        for name in ("module.js", "bundle.cjs"):
            self.write("dist/" + name, "throw Error()\n//# sourceMappingURL=" + name + ".map")
            self.write("dist/" + name + ".map",
                       dict(version=3, file=name, mappings="AAAA", sourceRoot="../src/",
                            sources=["entry.ts"], sourcesContent=["export const file = " + repr(name)]))
        self.f.write("package-lock.json", "unstaged")
        for mode, name in [(False, "module.js"), (True, "bundle.cjs")]:
            result = self.resolve(commonjs=mode)
            entry = "dist/" + name
            self.assertEqual((result["entry"], result["version"], result["lock"]),
                             (entry, fixtures.VERSION, "package-lock.json"))
            self.assertEqual(list(result["files"]), [entry])
            self.assertEqual(result["mapping"], {entry: dict(source="src/entry.ts",
                                                             text="export const file = " + repr(name))})
            self.assertFalse(result["gaps"])
            self.assertNotIn(str(self.f.repo), json.dumps(result))

    def test_exports_restrictions_and_conditions(self):
        self.f.install(exports={
            ".": {"types": "./index.d.ts", "import": "./index.js", "require": "./entry.cjs"},
            "./api/*": {"import": "./lib/*.mjs"}, "./api/internal": None,
            "./custom": {"browser": "./browser.js", "default": "./index.js"},
            "./stopped": {"default": None, "import": "./index.js"},
        })
        self.write("entry.cjs", "module.exports = {}")
        self.write("lib/home.mjs", "export {}")
        self.write("lib/internal.mjs", "export {}")
        self.assertEqual(self.resolve()["entry"], "index.js")
        self.assertEqual(self.resolve(commonjs=True)["entry"], "entry.cjs")
        self.assertEqual(self.resolve("/api/home")["entry"], "lib/home.mjs")
        self.assertTrue(self.resolve("/custom")["gaps"])
        for suffix, mode in [("/api/home", True), ("/api/internal", False), ("/lib/home.mjs", False),
                             ("/stopped", False)]:
            with self.subTest(suffix=suffix), self.assertRaises(Problem):
                self.resolve(suffix, mode)

    def test_only_reachable_sources_and_limits(self):
        self.write("index.js", """
        export * from "./lib/first"
        require("./second.cjs")
        import "./third.js"
        // require("./unused")
        import("./unused" + suffix)
        const message = "import './unused'"
        export * from "outside"
        """)
        self.write("lib/first.js", "export * from '../index.js'")
        self.write("second.cjs", "require('./third')")
        self.write("third.js", "export function read() {}")
        self.write("unused.js", "throw Error('unreachable')")
        result = self.resolve()
        self.assertEqual(list(result["files"]), ["index.js", "lib/first.js", "second.cjs", "third.js"])
        self.assertFalse(result["gaps"])
        for key in ("MAX_REFERENCES", "MAX_FILES"):
            with self.subTest(limit=key), patch.object(runtime, key, 1):
                self.assertTrue(self.resolve()["gaps"])
        with patch.object(runtime, "MAX_TOTAL", 1), self.assertRaises(Problem):
            self.resolve()

    def test_multiple_source_directives_and_auxiliary_maps(self):
        self.write("index.js", "export * from './worker';//# sourceMappingURL=index.js.map")
        self.write("worker.js", "export {};/*# sourceMappingURL=worker.js.map */")
        self.write("index.js.map", dict(version=3, mappings="AAAA", sources=["source.ts"],
                                        sourcesContent=["export {};"]))
        self.write("worker.js.map", dict(version=3, mappings="AAAA", sources=["one.ts", "two.ts"],
                                         sourcesContent=["export {};", "export {};"]))
        result = self.resolve()
        self.assertEqual(list(result["mapping"]), ["index.js"])
        self.assertEqual(len(result["gaps"]), 1)
        self.assertIn("worker.js", result["gaps"][0])
        self.write("index.js", "//# sourceMappingURL=index.js.map\n//# sourceMappingURL=index.js.map")
        result = self.resolve()
        self.assertFalse(result["mapping"])
        self.assertTrue(result["gaps"])

    def test_missing_wrong_or_shadowed_installation(self):
        self.f.install(version="9.9.9")
        with self.assertRaises(Problem):
            self.resolve()
        self.f.install()
        self.f.install(location="apps/one/" + fixtures.PACKAGE)
        with self.assertRaises(Problem):
            self.resolve()
        with self.assertRaises(Problem):
            runtime.resolve(self.f.repo, "HEAD", fixtures.SOURCE, fixtures.NAME)

    def test_invalid_or_external_map_does_not_substitute_source(self):
        self.write("index.js", "export {}\n//# sourceMappingURL=index.js.map")
        data = dict(version=3, mappings="AAAA", sources=["input.ts"], sourcesContent=["fixture"])
        for change in [dict(file="other.js"), dict(sources=["../input.ts"]), dict(sourceRoot="/"),
                       dict(sources=["https://example.invalid/data.js"]), dict(version=2),
                       dict(sources=["a.ts", "b.ts"], sourcesContent=["a", "b"]),
                       dict(sourcesContent=[None]), dict(sourcesContent=["a\0b"]),
                       dict(sourcesContent=["ghp_" + "a" * 35]), dict(sources=["node_modules/lib.js"])]:
            self.write("index.js.map", {**data, **change})
            result = self.resolve()
            self.assertFalse(result["mapping"])
            self.assertTrue(result["gaps"])
            self.assertNotIn("fixture", str(result["gaps"]))
        for target in ("../outside.map", "https://example.invalid/index.map", "data:application/json,{}"):
            self.write("index.js", "export {}\n//# sourceMappingURL=" + target)
            with patch.object(runtime.lib, "_read", wraps=runtime.lib._read) as read:
                result = self.resolve()
            self.assertEqual([c.args[1] for c in read.call_args_list], ["package.json", "index.js"])
            self.assertTrue(result["gaps"])
            self.assertFalse(result["mapping"])

    def test_reject_unsafe_links_and_paths(self):
        outside = self.f.write("elsewhere/other.js", "outside")
        root = self.f.repo / fixtures.PACKAGE
        (root / "linked.js").symlink_to(outside)
        os.link(outside, root / "hardlinked.js")
        for target in ("../outside.js", "node_modules/pkg/index.js", "linked.js", "hardlinked.js"):
            self.f.install(main=target)
            with self.subTest(target=target), self.assertRaises(Problem):
                self.resolve()
        self.f.install()
        self.write("index.js", "export * from './linked.js'\n//# sourceMappingURL=local.map")
        (root / "local.map").symlink_to(outside)
        result = self.resolve()
        self.assertEqual(len(result["gaps"]), 2)
        self.assertFalse(result["mapping"])
        self.assertEqual(list(result["files"]), ["index.js"])


if __name__ == "__main__":
    unittest.main()
