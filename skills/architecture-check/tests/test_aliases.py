"""Check path aliases against small, isolated TypeScript projects."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "scripts/check.py"
SINGLE = {"source": "src", "layers": {"view": ["view"], "engine": ["engine"]}}


def tsconfig(paths, **other):
    return json.dumps({"compilerOptions": {"paths": paths, **other}})


class AliasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        files = {
            "tsconfig.json": tsconfig({"@/*": ["./src/*"], "engine/*": ["./src/engine/*"]}),
            "src/view/instruments.tsx": (
                'import "@/engine/drive";\n'
                'export * from "engine/drive";\n'
                'type A = import("@/engine/drive").A;\n'
                'const load = () => import(`@/engine/drive`);\n'
                'import type { A } from "engine/drive";\n'
                'const drive = require("@/engine/drive");\n'
                'import "../engine/drive.ts";\n'
            ),
            "src/engine/drive.ts": "export type A = number;",
            "src/view/slate.tsx": "export const Slate = () => <div/>;",
            "src/view/trace.mts": "export const time = 0;",
            "src/view/time.fake/index.ts": "export const now = 0;",
            "src/view/time.fake/mock.ts": 'import "../slate.tsx";',
            "src/view/use-time.ts": (
                'import "@/view/time.fake";\n'
                'import "./time.fake/index.ts";\n'
                'import "@/view/time.fake/mock";\n'
            ),
            "src/view/assets.tsx": (
                'import "./slate.tsx";\nimport "./trace.mts";\nimport "./dome.json";\n'
                'import "@/view/frame.weird?raw";\nimport "./frame.weird";\nimport "@/view/plot.svg";\n'
                'import "node:path";\nimport "@observatory/ui";\nimport "engine-tools/guide";\n'
            ),
            "src/view/dome.json": "{}",
            "src/view/frame.weird": "this is an asset",
            "src/view/plot.svg": "<svg/>",
            "src/view/field.ts": 'import "@/engine/drive.ts?raw";',
        }
        cls.write_files(cls.root, files)
        cls.result = cls.check(cls.root, SINGLE)
        cls.found = json.loads(cls.result.stdout) if cls.result.stdout else []

    @staticmethod
    def write_files(root, files):
        for name, data in files.items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(data, encoding="utf-8")

    @staticmethod
    def check(root, policy, *args):
        config = root / "architecture.json"
        config.write_text(json.dumps(policy), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(CHECK), str(root), "--config", str(config), "--json", *args],
            capture_output=True, text=True,
        )

    def inspect_project(self, files, policy=SINGLE, *args):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_files(root, files)
            return self.check(root, policy, *args)

    def test_all_import_forms_use_the_same_dependency_key(self):
        self.assertEqual(self.result.returncode, 1, self.result.stderr)
        rows = [r for r in self.found if r["file"] == "src/view/instruments.tsx"]
        self.assertEqual([r["line"] for r in rows], list(range(1, 8)))
        self.assertEqual([r["key"] for r in rows],
                         [["dependency", "src/view/instruments.tsx", "engine/drive.ts"]] * 7)

    def test_other_extensions_and_real_assets_pass(self):
        self.assertEqual(self.result.returncode, 1, self.result.stderr)
        self.assertFalse([r for r in self.found if r["file"] == "src/view/assets.tsx"])

    def test_raw_query_does_not_hide_source_edges(self):
        rows = [r["key"] for r in self.found if r["file"] == "src/view/field.ts"]
        self.assertEqual(rows, [["dependency", "src/view/field.ts", "engine/drive.ts"]])

    def test_fake_folder_and_index_cannot_reach_production(self):
        rows = [r for r in self.found if r["file"] == "src/view/use-time.ts"]
        self.assertEqual([r["rule"] for r in rows], ["test-dependency"] * 3)
        self.assertEqual(rows[0]["key"], rows[1]["key"])
        self.assertEqual(rows[0]["key"][-1], "view/time.fake/index.ts")

    def test_monorepo_nearest_config_extends_and_outside_roots(self):
        files = {
            "tsconfig.json": tsconfig({"@/*": ["./unused/*"]}),
            "configs/paths.json": (
                '{ // inherited aliases are relative to this config\n'
                ' "compilerOptions": { "paths": { "@/*": ["../portal/src/*"],'
                ' "@/utils/*": ["../shared/src/utils/*"], "draw/*": ["../shared/src/*"],'
                ' "draw/chart": ["../portal/src/local.ts"],'
                ' "sys/*": ["../outside/*"], }, }, }'
            ),
            "portal/tsconfig.json": '{"extends": "../configs/paths"}',
            "portal/src/local.ts": 'export const size = 1;',
            "portal/src/pages/show.ts": (
                'import "@/local";\nimport "@/utils/paint";\nimport "draw/chart";\n'
                'import "draw/finder";\nimport "sys/a";\nimport "../../../shared/src/utils/paint.ts";\n'
            ),
            "shared/tsconfig.json": tsconfig({"@/*": ["./src/*"]}),
            "shared/src/utils/paint.ts": "export const paint = 'indigo';",
            "shared/src/finder/index.ts": 'import "@/utils/paint";',
            "outside/a.ts": "export {};",
        }
        policy = {
            "sources": ["portal/src", "shared/src"],
            "layers": {"portal/src": ["portal/src"], "shared/src": ["shared/src"]},
        }
        result = self.inspect_project(files, policy)
        self.assertEqual(result.returncode, 1, result.stderr)
        findings = json.loads(result.stdout)
        self.assertEqual([(r["rule"], r["line"]) for r in findings],
                         [("dependency", 2), ("dependency", 4), ("outside-source", 5), ("dependency", 6)])
        self.assertEqual(findings[0]["key"], ["dependency", "portal/src/pages/show.ts", "shared/src/utils/paint.ts"])
        self.assertEqual(findings[0]["key"], findings[3]["key"])
        self.assertEqual(findings[1]["key"][-1], "shared/src/finder/index.ts")

    def test_alias_is_resolved_per_importer_even_with_identical_specifiers(self):
        files = {
            "src/view/tsconfig.json": tsconfig({"local": ["./self"]}),
            "src/view/self.ts": 'import "local";',
            "src/engine/tsconfig.json": tsconfig({"local": ["../view/self"]}),
            "src/engine/session.ts": 'import "local";',
        }
        result = self.inspect_project(files)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([r["key"] for r in json.loads(result.stdout)],
                         [["dependency", "src/engine/session.ts", "view/self.ts"]])

    def test_base_url_and_fallback_preserve_group_boundaries(self):
        files = {
            "tsconfig.json": tsconfig({"lens/*": ["missing/*", "view/atlas/*"]}, baseUrl="./src"),
            "src/view/sky/plot.ts": 'import "lens/angle";',
            "src/view/atlas/angle.ts": "export {};",
        }
        policy = SINGLE | {"groups": [{"layers": ["view"]}]}
        result = self.inspect_project(files, policy)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["key"],
                         ["group-boundary", "src/view/sky/plot.ts", "view/atlas/angle.ts"])

    def test_external_build_output_and_type_shims_are_explicit(self):
        files = {
            "tsconfig.json": tsconfig({
                "spectra/*": ["./vendor/dist/*"],
                "lookup": ["./node_modules/@types/lookup/index.d.ts"],
                "edge": ["./vendor/dist-old/panel.ts"],
            }),
            "src/view/index.ts": 'import "spectra/card";\nimport "lookup";\nimport "edge";',
            "vendor/dist-old/panel.ts": "export {};",
        }
        result = self.inspect_project(files, SINGLE | {"externalPaths": ["vendor/dist"]})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([(r["rule"], r["line"]) for r in json.loads(result.stdout)], [("outside-source", 3)])

    def test_missing_generated_output_does_not_hide_a_source_fallback(self):
        result = self.inspect_project({
            "tsconfig.json": tsconfig({"scope/*": ["./generated/*", "./src/engine/*"]}),
            "src/view/canvas.ts": 'import "scope/drive";',
            "src/engine/drive.ts": "export {};",
        }, SINGLE | {"externalPaths": ["generated"]})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["key"][-1], "engine/drive.ts")

    def test_unbuilt_output_requires_an_explicit_exception(self):
        files = {
            "tsconfig.json": tsconfig({"ui/*": ["./generated/*"]}),
            "src/view/screen.ts": 'import "ui/chart";',
        }
        result = self.inspect_project(files)
        self.assertEqual(result.returncode, 2)
        self.assertIn("ui/chart", result.stderr)
        allowed = self.inspect_project(files, SINGLE | {"externalPaths": ["generated"]})
        self.assertEqual((allowed.returncode, json.loads(allowed.stdout)), (0, []))

    def test_non_package_shorthand_requires_a_mapping(self):
        result = self.inspect_project({"src/view/display.ts": 'import "@/engine/drive";'})
        self.assertEqual(result.returncode, 2)
        self.assertIn("@/engine/drive", result.stderr)

    def test_explicit_js_resolves_the_actual_ts_implementation(self):
        files = {
            "tsconfig.json": tsconfig({"models/*": ["./src/engine/*"]}),
            "src/view/project.ts": 'import "models/drift.js";\nimport "../engine/drift.js";',
            "src/engine/drift.ts": "export {};",
        }
        result = self.inspect_project(files, SINGLE | {"severity": {"extension": "off"}})
        self.assertEqual(result.returncode, 1)
        self.assertEqual([r["key"][-1] for r in json.loads(result.stdout)], ["engine/drift.ts"] * 2)

    def test_explicit_script_extensions_and_non_code_assets(self):
        result = self.inspect_project({
            "src/view/plot.ts": 'import "./x.cts"; import "./s.cjs"; import "./y.js"; import "./world.bin?raw";',
            "src/view/x.cts": "export {};",
            "src/view/s.cjs": "module.exports = {};",
            "src/view/y.js": "export default 1;",
            "src/view/world.bin": "opaque data",
        })
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "[]"))

    def test_node_modules_and_external_builds_are_not_scanned(self):
        result = self.inspect_project({
            "src/view/play.ts": "export {};",
            "src/view/node_modules/lib/broken.ts": "export const bad = ;",
            "src/view/output/broken.ts": "export const bad = ;",
        }, SINGLE | {"externalPaths": ["src/view/output"]})
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "[]"))

    def test_symlinked_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_files(root, {"src/view/page.ts": "export {};", "other/file.ts": "export {};"})
            (root / "src/view/mirror").symlink_to(root / "other", target_is_directory=True)
            result = self.check(root, SINGLE)
            self.assertEqual(result.returncode, 2)
            self.assertIn("mirror", result.stderr)

    def test_file_url_is_case_insensitive(self):
        result = self.inspect_project({"src/view/page.ts": 'import "FILE:///outside/hidden.ts";'})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)[0]["rule"], "absolute-import")

    def test_unresolved_alias_stops_without_partial_results(self):
        for bad in ("@/view/ghost", "@/view/ghost.css", "@/view/ghost.svg?raw", "lens/missing"):
            with self.subTest(bad=bad):
                result = self.inspect_project({
                    "tsconfig.json": tsconfig({"@/*": ["./src/*"], "lens/*": ["./src/engine/*"]}),
                    "src/view/index.ts": 'import "../engine/lens.ts";\nimport "' + bad + '";',
                    "src/engine/lens.ts": "export const lens = 1;",
                })
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertIn("src/view/index.ts:2", result.stderr)
                self.assertIn("tsconfig.json", result.stderr)
                self.assertIn(bad, result.stderr)

    def test_broken_extends_stops(self):
        result = self.inspect_project({
            "tsconfig.json": '{"extends":"./missing.json"}',
            "src/view/index.ts": 'import "maps/engine";',
        })
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("tsconfig.json", result.stderr)
        self.assertIn("missing.json", result.stderr)

    def test_malformed_paths_stop_even_if_nothing_matches(self):
        result = self.inspect_project({
            "tsconfig.json": tsconfig({"map/**": ["./src/engine/*"]}),
            "src/view/index.ts": 'import "other";',
        })
        self.assertEqual(result.returncode, 2)
        self.assertIn("paths", result.stderr)

    def test_outside_repository_is_not_a_package(self):
        result = self.inspect_project({
            "tsconfig.json": tsconfig({"field/*": ["../sibling/*"], "old/*": ["../sibling/.cache/*"]}),
            "src/view/index.ts": 'import "field/drive";\nimport "old/drive";',
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([r["rule"] for r in json.loads(result.stdout)], ["outside-source"] * 2)

    def test_relative_source_query_keeps_dependency(self):
        result = self.inspect_project({
            "src/view/index.ts": 'import "../engine/mirror.ts?raw";',
            "src/engine/mirror.ts": "export {};",
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["key"], ["dependency", "src/view/index.ts", "engine/mirror.ts"])

    def test_external_folder_matches_whole_segment_when_scanning(self):
        result = self.inspect_project({
            "src/view/output/generated.ts": "export const broken = ;",
            "src/view/output-old/screen.ts": 'import "../../engine/main.ts";',
            "src/engine/main.ts": "export {};",
        }, SINGLE | {"externalPaths": ["src/view/output"]})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([r["file"] for r in json.loads(result.stdout)], ["src/view/output-old/screen.ts"])

    def test_external_symlink_cannot_resolve_an_asset_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            self.write_files(root, {
                "tsconfig.json": tsconfig({"images/*": ["./art/*"]}),
                "src/view/index.ts": 'import "images/sky.svg";',
            })
            target = Path(temp) / "other.svg"
            target.write_text("<svg/>", encoding="utf-8")
            (root / "art").mkdir()
            (root / "art/sky.svg").symlink_to(target)
            result = self.check(root, SINGLE)
            self.assertEqual(result.returncode, 2)
            self.assertIn("images/sky.svg", result.stderr)

    def test_caches_are_excluded_before_following_links(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_files(root, {
                "src/view/visible.ts": "export {};",
                "src/view/.next/output.ts": "export const missing = ;",
                "src/view/.cache-old/screen.ts": 'import "../../engine/main.ts";',
                "other/junk.ts": "export const missing = ;",
            })
            (root / "src/view/.cache").symlink_to(root / "other", target_is_directory=True)
            result = self.check(root, SINGLE)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual([r["file"] for r in json.loads(result.stdout)], ["src/view/.cache-old/screen.ts"])

    def test_jsconfig_and_base_url_without_paths(self):
        result = self.inspect_project({
            "jsconfig.json": tsconfig({"stars/*": ["engine/*"]}, baseUrl="./src"),
            "src/view/chart.jsx": 'import "stars/data";\nimport "engine/data";\nimport "react";',
            "src/engine/data.js": "export {};",
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([i["key"][-1] for i in json.loads(result.stdout)], ["engine/data.js"] * 2)

    def test_base_url_only(self):
        result = self.inspect_project({
            "tsconfig.json": '{"compilerOptions":{"baseUrl":"./src"}}',
            "src/view/show.ts": 'import "engine/core";',
            "src/engine/core.ts": "export {};",
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["key"][-1], "engine/core.ts")

    def test_solution_selects_the_reference_that_owns_the_file(self):
        result = self.inspect_project({
            "tsconfig.json": json.dumps({"files": [], "references": [
                {"path": "./tsconfig.tools.json"}, {"path": "./tsconfig.app.json"},
            ]}),
            "tsconfig.app.json": json.dumps({
                "include": ["src/view/**/*"], "compilerOptions": {"paths": {"model/*": ["./src/engine/*"]}},
            }),
            "tsconfig.tools.json": json.dumps({
                "include": ["src/engine"], "compilerOptions": {"paths": {"model/*": ["./src/view/*"]}},
            }),
            "src/view/plot.tsx": 'import "model/star";',
            "src/engine/star.ts": 'import "model/plot";',
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([r["key"][-1] for r in json.loads(result.stdout)], ["view/plot.tsx", "engine/star.ts"])

    def test_ambiguous_references_allow_explicit_config(self):
        files = {
            "tsconfig.json": '{"files":[],"references":[{"path":"./a.json"},{"path":"./b.json"}]}',
            "a.json": tsconfig({"feed": ["./src/engine/pulse.ts"]}),
            "b.json": tsconfig({"feed": ["./src/view/pulse.ts"]}),
            "src/engine/pulse.ts": "export {};",
            "src/view/pulse.ts": 'import "feed";',
        }
        self.assertEqual(self.inspect_project(files).returncode, 2)
        chosen = self.inspect_project(files, SINGLE | {"tsconfig": "a.json"})
        self.assertEqual(chosen.returncode, 1, chosen.stderr)
        self.assertEqual(json.loads(chosen.stdout)[0]["key"][-1], "engine/pulse.ts")
        self.assertEqual(self.inspect_project(files, SINGLE | {"tsconfig": "missing.json"}).returncode, 2)

    def test_unknown_non_package_prefixes_stop(self):
        for spec in ("~/instruments", "#/instruments", "#undefined"):
            with self.subTest(spec=spec):
                result = self.inspect_project({"src/view/chart.ts": f'import "{spec}";'})
                self.assertEqual(result.returncode, 2)
                self.assertIn(spec, result.stderr)

    def test_package_imports_obey_nearest_manifest(self):
        result = self.inspect_project({
            "package.json": json.dumps({"imports": {"#axis/*": "./src/view/*.js"}}),
            "src/view/package.json": json.dumps({"imports": {"#axis/*": "./impl/*.js"}}),
            "src/view/impl/drive.ts": "export {};",
            "src/view/display.ts": 'import "#axis/drive";',
            "src/view/drive.ts": "export {};",
            "src/engine/move.ts": 'import "#axis/drive";',
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([i["key"] for i in json.loads(result.stdout)],
                         [["dependency", "src/engine/move.ts", "view/drive.ts"]])

    def test_workspace_name_and_exported_subpath(self):
        result = self.inspect_project({
            "package.json": json.dumps({"workspaces": ["src/*"]}),
            "src/engine/package.json": json.dumps({
                "name": "@sky/engine", "exports": {".": "./axis.js", "./track": "./track.js"},
            }),
            "src/engine/axis.ts": "export {};",
            "src/engine/track.ts": "export {};",
            "src/view/start.ts": 'import "@sky/engine";\nexport * from "@sky/engine/track";',
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([i["key"][-1] for i in json.loads(result.stdout)], ["engine/axis.ts", "engine/track.ts"])

    def test_installed_package_fallback_only_after_local_alias(self):
        result = self.inspect_project({
            "tsconfig.json": tsconfig({"@obs/*": ["./src/engine/*"], "*": ["./src/*"]}),
            "src/view/show.ts": (
                'import "react";\nimport "@obs/ui";\nimport "@obs/chart";\n'
                'import "fs";\nimport "lenses";\nimport "@obs/ui/panel";'
            ),
            "src/engine/chart.ts": "export {};",
            "node_modules/react/package.json": '{"name":"react","main":"index.js"}',
            "node_modules/react/index.js": "export {};",
            "node_modules/lenses/package.json": '{"name":"lenses"}',
            "node_modules/@obs/ui/package.json": '{"name":"@obs/ui"}',
            "node_modules/@obs/ui/index.js": "export {};",
            "node_modules/@obs/ui/panel.js": "export {};",
            "node_modules/@obs/chart/index.js": "export {};",
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([(i["line"], i["key"][-1]) for i in json.loads(result.stdout)], [(3, "engine/chart.ts")])

    def test_undeclared_subpath_in_installed_package_cannot_hide_missing_alias(self):
        result = self.inspect_project({
            "tsconfig.json": tsconfig({"@obs/*": ["./src/engine/*"]}),
            "src/view/show.ts": 'import "@obs/ui/ghost";',
            "node_modules/@obs/ui/package.json": '{"name":"@obs/ui","main":"index.js"}',
            "node_modules/@obs/ui/index.js": "export {};",
        })
        self.assertEqual(result.returncode, 2)
        self.assertIn("@obs/ui/ghost", result.stderr)

    def test_solution_defaults_do_not_override_the_application_config(self):
        result = self.inspect_project({
            "tsconfig.json": '{"compilerOptions":{"baseUrl":"."},"files":[],"references":[{"path":"./app.json"}]}',
            "app.json": tsconfig({"sky": ["./src/engine/light.ts"]}),
            "src/view/show.ts": 'import "sky";',
            "src/engine/light.ts": "export {};",
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["key"][-1], "engine/light.ts")

    def test_ambiguous_or_overlapping_sources_are_configuration_errors(self):
        for policy in (SINGLE | {"sources": ["src"]}, {"layers": SINGLE["layers"], "sources": ["src", "src/view"]}):
            result = self.inspect_project({"src/view/page.ts": "export {};"}, policy)
            self.assertEqual(result.returncode, 2)

    def test_linked_package_is_internal_from_the_nearest_node_modules(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_files(root, {
                "src/view/index.ts": 'import "@sky/local";',
                "src/engine/package.json": '{"name":"@sky/local","types":"./dist/index.d.ts"}',
                "src/engine/dist/index.d.ts": "export {};",
            })
            link = root / "src/view/node_modules/@sky/local"
            link.parent.mkdir(parents=True)
            link.symlink_to(root / "src/engine", target_is_directory=True)
            result = self.check(root, SINGLE)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result.stdout)[0]["key"][-1], "engine/dist/index.d.ts")

    def test_external_workspace_and_vendor_fallback(self):
        result = self.inspect_project({
            "package.json": '{"workspaces":["vendor/*"]}',
            "vendor/clock/package.json": '{"name":"clock","exports":{".":"./index.ts"}}',
            "src/view/index.ts": 'import "clock/private"; import "kit";',
            "node_modules/kit/package.json": '{"name":"kit"}',
            "tsconfig.json": tsconfig({"kit":["./not-found"]}),
        }, SINGLE | {"externalPaths":["vendor/clock"]})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_vendor_manifest_must_be_inside_dependency_directory(self):
        probe = """
            import { isVendorManifest } from './scripts/packages.mjs';
            const folders = ['a/node_modules/kit', 'node_modules-old/kit', 'src/kit', '../node_modules/kit'];
            console.log(JSON.stringify(folders.map(f => isVendorManifest('/repo', { packageDirectory:'/repo/' + f }))));
        """
        result = subprocess.check_output(["node", "--input-type=module", "-e", probe],
                                         cwd=CHECK.parents[1], text=True)
        self.assertEqual(json.loads(result), [True, False, False, False])

    def test_installed_directory_must_really_be_inside_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            modules = root / "node_modules"
            modules.mkdir()
            (modules / "outside").symlink_to(root.parent, target_is_directory=True)
            probe = """
                import { projectFiles } from './scripts/project.mjs';
                const fs = projectFiles({root:process.argv[1], base:'src', inputs:[], externalPaths:[]});
                console.log(Boolean(fs.installed(process.argv[2])));
            """
            response = subprocess.check_output(
                ["node", "--input-type=module", "-e", probe, str(root), str(modules / "outside")],
                cwd=CHECK.parents[1], text=True)
            self.assertEqual(response.strip(), "false")

    def test_file_dependency_without_an_install(self):
        result = self.inspect_project({
            "src/view/package.json": '{"dependencies":{"@sky/local":"file:../engine"}}',
            "src/view/index.ts": 'import "@sky/local";',
            "src/engine/package.json": '{"name":"@sky/local","main":"./light.js"}',
            "src/engine/light.ts": "export {};",
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["key"][-1], "engine/light.ts")

    def test_pnpm_without_installed_links(self):
        result = self.inspect_project({
            "pnpm-workspace.yaml": "packages:\n  - 'src/*'\n  - '!src/unused'\n",
            "src/engine/package.json": '{"name":"@sky/engine","exports":"./drive.ts"}',
            "src/engine/drive.ts": "export {};",
            "src/view/display.ts": 'import "@sky/engine";',
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["key"][-1], "engine/drive.ts")

    def test_unbuilt_package_needs_an_exact_external_output(self):
        for entry in ({"main": "./dist/index.js"}, {"exports": {".": {"types": "./dist/index.d.ts"}}}):
            files = {
                "package.json": '{"workspaces":{"packages":["src/*"]}}',
                "src/view/panel.ts": 'import "scope";',
                "src/engine/package.json": json.dumps({"name": "scope", **entry}),
            }
            with self.subTest(entry=entry):
                failure = self.inspect_project(files, SINGLE | {"externalPaths": ["src/engine/dist-old"]})
                self.assertEqual(failure.returncode, 2, failure.stdout)
                self.assertIn("src/engine/package.json", failure.stderr)
                self.assertIn("dist/", failure.stderr)
                self.assertIn("scope", failure.stderr)
                ok = self.inspect_project(files, SINGLE | {"externalPaths": ["src/engine/dist"]})
                self.assertEqual((ok.returncode, ok.stdout.strip()), (0, "[]"), ok.stderr)

    def test_missing_workspace_entry_does_not_fall_through(self):
        result = self.inspect_project({
            "package.json": '{"workspaces":["src/*"]}',
            "src/engine/package.json": '{"name":"scope","exports":{".":"./dist/index.js"}}',
            "src/view/panel.ts": 'import "scope/hidden";',
        }, SINGLE | {"externalPaths": ["src/engine/dist"]})
        self.assertEqual(result.returncode, 2)
        self.assertIn("scope/hidden", result.stderr)

    def test_file_dependency_in_an_excluded_submodule(self):
        files = {
            "src/view/package.json": '{"dependencies":{"lens":"file:../../vendor/optics"}}',
            "src/view/index.ts": 'import "lens";',
        }
        self.assertEqual(self.inspect_project(files).returncode, 2)
        result = self.inspect_project(files, SINGLE | {"externalPaths": ["vendor/optics"]})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_excluded_workspace_and_nested_workspaces(self):
        result = self.inspect_project({
            "package.json": '{"workspaces":["unused/*","!unused/excluded"]}',
            "unused/excluded/package.json": '{"name":"ignore-me"}',
            "src/package.json": '{"workspaces":["engine"]}',
            "src/engine/package.json": '{"name":"light","main":"./sensor.js"}',
            "src/engine/sensor.ts": "export {};",
            "src/view/panel.ts": 'import "ignore-me";\nimport "light";',
        })
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([(i["line"],i["key"][-1]) for i in json.loads(result.stdout)], [(2, "engine/sensor.ts")])

    def test_invalid_manifests_and_workspace_roots_stop(self):
        for manifest in ("{", '{"workspaces":["../other"]}', '{"workspaces":true}', '{"workspaces":["src/*"]}'):
            with self.subTest(manifest=manifest):
                result = self.inspect_project({
                    "package.json": manifest, "src/view/start.ts": "export {};",
                    "src/engine/package.json": '{"name":"dup"}', "src/view/package.json": '{"name":"dup"}',
                })
                self.assertEqual(result.returncode, 2)
                self.assertIn("package.json", result.stderr)

    def test_package_asset_matching_alias_requires_a_real_file(self):
        files = {
            "tsconfig.json": tsconfig({"@obs/*": ["./src/*"]}),
            "src/view/index.ts": 'import "@obs/ui/dist/chart.css?raw";',
            "node_modules/@obs/ui/package.json": '{"name":"@obs/ui"}',
        }
        self.assertEqual(self.inspect_project(files).returncode, 2)
        files["node_modules/@obs/ui/dist/chart.css"] = "svg {}"
        result = self.inspect_project(files)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_explicit_cache_roots_are_configuration_errors(self):
        for folder in ("src/.cache/tmp", "lib/.next"):
            with self.subTest(folder=folder):
                result = self.inspect_project({folder + "/view/a.ts": "export {};"}, SINGLE | {"source": folder})
                self.assertEqual(result.returncode, 2)

    def test_config_priority_and_local_paths_on_parent(self):
        files = {
            "jsconfig.json": tsconfig({"mirror": ["./src/view/page.ts"]}),
            "tsconfig.json": json.dumps({
                "references": [{"path": "./part.json"}],
                "compilerOptions": {"paths": {"mirror": ["./src/engine/lib.ts"]}},
            }),
            "part.json": tsconfig({"mirror": ["./src/view/page.ts"]}),
            "src/view/page.ts": 'import "mirror";',
            "src/engine/lib.ts": "export {};",
        }
        self.assertEqual(self.inspect_project(files).returncode, 1)
        invalid = self.inspect_project(files, SINGLE | {"tsconfig": "not-json.ts"}, "--status")
        self.assertEqual(invalid.returncode, 2)
        self.assertIn(".json", invalid.stderr)

    def test_nested_solution_and_no_base_url_fallback_on_match(self):
        files = {
            "tsconfig.json": '{"files":[],"references":[{"path":"./part.json"}]}',
            "part.json": '{"files":[],"references":[{"path":"./leaf.json"}]}',
            "leaf.json": tsconfig({"engine/*": ["./missing/*"]}, baseUrl="./src"),
            "src/view/page.ts": 'import "engine/lib";',
            "src/engine/lib.ts": "export {};",
        }
        result = self.inspect_project(files)
        self.assertEqual(result.returncode, 2)
        self.assertIn("leaf.json", result.stderr)
