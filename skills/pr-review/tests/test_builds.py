"""Static build checks use only synthetic snapshot files."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import builds

BUILD = r"""
const path = require("node:path")
const resolver = {
  name: "only-ts",
  setup(build) {
    build.onResolve({filter: /^@\//}, args => ({
      path: path.join(__dirname, "..", "src", args.path.slice(2)) + ".ts"
    }))
  }
}
require("esbuild").build({entryPoints: ["main.ts"], plugins: [resolver]})
"""
TREE = {
    "worker/package.json": '{"scripts":{"build":"node compile.js"}}',
    "worker/compile.js": BUILD,
    "worker/main.ts": 'import "../src/use";',
    "web/build.js": 'build({entryPoints: {app: "./app.ts"}})',
    "web/app.ts": 'export * from "@lib/use";',
    "web/tsconfig.json": '{"compilerOptions":{"paths":{"@lib/*":["../src/*"]}}}',
    "src/tsconfig.json": '{"extends":"../base"}',
    "base.json": '{"compilerOptions":{"paths":{"@/*":["src/*"]}}}',
    "src/use.ts": 'export { read } from "@/math";',
    "src/math.ts": "export function read() {return 0}",
    "other/build.js": BUILD,
    "other/main.ts": 'import "./absent";',
}


class Builds(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def analyze(self, changes, tree=TREE):
        for name, files in (("repo", {**tree, **changes}), ("before", tree)):
            for file, content in files.items():
                if content is None:
                    continue
                path = self.root / name / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
        data = builds.analyze(self.root, {"changed": list(changes)})
        saved = (self.root / "builds.json").read_text()
        self.assertEqual(json.loads(saved), data)
        self.assertNotIn(str(self.root), saved)
        return data

    def test_esm_config_dir_with_local_constants(self):
        config = """
import {fileURLToPath} from "node:url"
const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
""" + BUILD.replace("args => ({", "args => { const tail = args.path.slice(2); return {").replace(
            "args.path.slice(2)) +", "tail) +"
        ).replace("}))", "}})")
        data = self.analyze(
            {"src/math.ts": None, "src/math/index.ts": TREE["src/math.ts"]},
            {**TREE, "worker/compile.js": config},
        )
        self.assertEqual(data["issues"][0]["expected"], "src/math.ts")
        self.assertEqual(data["issues"][0]["resolved"], "src/math/index.ts")

    def test_index_move_breaks_only_one_consumer(self):
        data = self.analyze({"src/math.ts": None, "src/math/index.ts": TREE["src/math.ts"]})
        self.assertEqual(data["warnings"], [])
        self.assertEqual({e["entry"] for e in data["entries"]}, {"worker/main.ts", "web/app.ts"})
        self.assertEqual(len(data["issues"]), 1)
        issue = data["issues"][0]
        self.assertEqual(issue["status"], "new")
        self.assertEqual(issue["chain"], ["worker/main.ts", "src/use.ts"])
        self.assertEqual(issue["kind"], "fixed-extension")
        self.assertEqual(issue["expected"], "src/math.ts")
        self.assertEqual(issue["resolved"], "src/math/index.ts")
        self.assertEqual(issue["previous"]["resolved"], "src/math.ts")
        self.assertIn("変更後のみ 1件", builds.overview(self.root))
        self.assertIn("B1 src/use.ts:1", builds.overview(self.root))
        report = builds.report(self.root)
        for s in (
            "B1",
            "repo/worker/compile.js:6",
            "repo/src/use.ts:1",
            "src/math/index.ts",
            "src/tsconfig.json",
        ):
            self.assertIn(s, report)

    def test_filtered_target_is_inconclusive(self):
        changes = {"src/math.ts": None, "src/math/index.ts": TREE["src/math.ts"]}
        self.analyze(changes)
        record = builds.analyze(self.root, {"changed": list(changes)}, tracked={"repo": set(TREE)})
        self.assertFalse(record["issues"][0]["absent"])
        self.assertEqual(record["issues"][0]["status"], "unknown")
        self.assertEqual(list(builds.questions(record)), [])

    def test_next_conventional_routes_and_shared_import(self):
        repo = {
            "store/package.json": json.dumps(
                {"scripts": {"build": 'env FLAG="x" next build --no-lint'}}
            ),
            "store/src/app/a/page.tsx": 'import "../shared"',
            "store/src/app/b/layout.tsx": 'import "../shared"',
            "store/src/app/_off/page.tsx": 'import "./missing"',
            "store/src/app/shared.ts": "export const ok = 1",
            "editor/package.json": '{"scripts":{"build":"next build"}}',
            "editor/pages/index.tsx": 'import "./widget"',
            "editor/pages/widget.tsx": "export const value = 1",
        }
        data = self.analyze(
            {
                "store/src/app/shared.ts": 'import "./missing"',
                "editor/pages/widget.tsx": "export const value = 2",
            },
            repo,
        )
        self.assertEqual([e["routes"] for e in data["entries"]], [2, 2])
        self.assertEqual(len(data["issues"]), 1)
        self.assertEqual(data["issues"][0]["file"], "store/src/app/shared.ts")
        self.assertEqual(data["issues"][0]["chain"][0], "store/src/app/a/page.tsx")
        self.assertIn("Next.js", builds.report(self.root))

    def test_existing_import_and_new_relative_missing(self):
        data = self.analyze({"other/main.ts": '\nimport "./absent";\nimport "./new";'})
        self.assertEqual(
            [(i["specifier"], i["status"]) for i in data["issues"]],
            [("./new", "new"), ("./absent", "existing")],
        )
        self.assertIn("before/other/main.ts:1", builds.report(self.root))

    def test_removed_file_previously_reachable(self):
        data = self.analyze({"src/math.ts": None})
        self.assertEqual({i["kind"] for i in data["issues"]}, {"fixed-extension", "unresolved"})
        self.assertEqual({i["status"] for i in data["issues"]}, {"new"})

    def test_command_chain_package_cwd_and_no_unrelated_warnings(self):
        tree = {
            "jobs/package.json": '{"scripts":{"build":"tsc && node commands/compile.js"}}',
            "jobs/commands/compile.js": BUILD.replace("main.ts", "src/index.ts"),
            "jobs/src/index.ts": 'import "@/pages/index";',
            "jobs/src/pages/index.ts": "export const size = 3",
            "unused/package.json": '{"scripts":{"build":"other-tool"}}',
            "unused/build.js": "bundle({entryPoints: detectEntries()})",
        }
        changes = {"jobs/src/index.ts": 'import "@/pages";'}
        data = self.analyze(changes, tree)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["issues"][0]["expected"], "jobs/src/pages.ts")
        self.assertEqual(data["issues"][0]["resolved"], "jobs/src/pages/index.ts")
        saved = self.root / "builds.json"
        saved.write_text("untouched")
        self.assertEqual(builds.scan(self.root, {"changed": list(changes)}), data)
        self.assertEqual(saved.read_text(), "untouched")

    def test_removed_entry_is_distinct_from_import(self):
        data = self.analyze({"worker/main.ts": None})
        self.assertEqual([i["kind"] for i in data["issues"]], ["entry"])
        self.assertEqual(data["issues"][0]["file"], "worker/compile.js")
        self.assertIn("ビルドの入口", builds.report(self.root))

    def test_workspace_source_and_cli_build(self):
        tree = {
            "util/package.json": '{"name":"@sample/math","source":"src/main.ts"}',
            "util/src/main.ts": "export const size = 3",
            "app/package.json": '{"scripts":{"build":"esbuild src/start.ts --bundle"}}',
            "app/src/start.ts": 'const m = require("@sample/math")',
        }
        data = self.analyze({"util/src/main.ts": "export const size = 4"}, tree)
        self.assertEqual(data["entries"][0]["after"], ["app/src/start.ts", "util/src/main.ts"])
        self.assertEqual(data["issues"], [])
        self.assertIn("静的確認、実行なし", builds.overview(self.root))

    def test_overview_only_shows_first_three_new_ids(self):
        data = self.analyze({"other/main.ts": "\n".join(f'import "./item{i}"' for i in range(4))})
        self.assertEqual(len(data["issues"]), 5)
        summary = builds.overview(self.root)
        self.assertIn("B3 other/main.ts:3", summary)
        self.assertNotIn("B4", summary)
        self.assertIn("B4", builds.report(self.root))
        self.assertIn("context ID builds", summary)

    def test_type_only_cycle_and_dynamic_rule(self):
        tree = {
            **TREE,
            "worker/compile.js": BUILD.replace("args.path.slice(2)", "compute(args.path)"),
            "src/use.ts": 'import "../worker/main"; import type {T} from "@/no";',
        }
        data = self.analyze(
            {"src/use.ts": 'import "../worker/main"; export type {X} from "@/other";'}, tree
        )
        self.assertEqual(len(data["entries"]), 2)
        self.assertEqual(data["issues"], [])
        self.assertIn("onResolve", builds.report(self.root))

    def test_conditional_rule_is_not_a_fixed_extension(self):
        tree = {
            **TREE,
            "worker/compile.js": BUILD.replace("build.onResolve", "if (enabled) build.onResolve"),
        }
        data = self.analyze({"src/math.ts": None, "src/math/index.ts": TREE["src/math.ts"]}, tree)
        self.assertEqual(data["issues"], [])
        self.assertTrue(any("onResolve" in w for w in data["warnings"]))

    def test_no_execution_or_outside_access(self):
        marker = self.root / "marker"
        script = f'require("fs").writeFileSync({json.dumps(str(marker))}, "bad");\n'
        decoy = self.root / "decoy.ts"
        decoy.write_text('import "./other-secret";')
        for side in ("before", "repo"):
            (self.root / side).mkdir()
            (self.root / side / "linked.ts").symlink_to(decoy)
        tree = {"build.js": script + 'build({entryPoints:["main.ts"]});', "main.ts": ""}
        data = self.analyze({"main.ts": script + 'import "./linked"; import "../decoy";'}, tree)
        self.assertFalse(marker.exists())
        self.assertEqual({i["specifier"] for i in data["issues"]}, {"./linked", "../decoy"})

    def test_old_data(self):
        for format_text in (builds.overview, builds.report):
            self.assertIn("記録なし", format_text(self.root))


if __name__ == "__main__":
    unittest.main(verbosity=2)
