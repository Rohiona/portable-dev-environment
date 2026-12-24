"""Literal constants and resolver independence, with synthetic observations only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CHECK = Path(__file__).resolve().parents[1] / "scripts/check.py"
ONLY = {"source": "src", "severity": {"as-const": "error"}}
LAYERS = {"source": "src", "layers": {"sky": ["sky"], "atlas": ["atlas"]}}
PAGE = "src/sky/observation.ts"


class ConstantTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.config = self.root / "config.json"
        self.write(PAGE, "export {};")

    def write(self, name, content):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env, text=True).strip()

    def run_cli(self, *args, policy=ONLY, code=0):
        self.config.write_text(json.dumps(policy))
        result = subprocess.run([sys.executable, "-B", CHECK, "--config", self.config, *args],
                                cwd=self.root, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result

    def run_check(self, *args, policy=ONLY, code=1):
        result = self.run_cli("--json", *args, policy=policy, code=code)
        if code == 2:
            self.assertTrue(result.stderr.strip())
            return result.stderr
        return json.loads(result.stdout)

    def assert_missing_warning(self, result, *paths):
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        for path in paths:
            self.assertEqual(result.stderr.count(path), 1, result.stderr)

    def test_literals_and_multiple_declarations(self):
        self.write(PAGE, """export const LENS_A = "blue", LENS_B2 = 8_192;
const Z = -12.5, Z_0 = 0, SPECTRA = `field`;
const MERCURY_VIEW = true, VENUS_VIEW = false;
const STARS_4 = [readStar()], VIEW_PORT = {origin: {x: 0}};
const ANGLE = ((2));""")
        rows = self.run_check()
        names = "LENS_A LENS_B2 Z Z_0 SPECTRA MERCURY_VIEW VENUS_VIEW STARS_4 VIEW_PORT ANGLE".split()
        self.assertEqual([r["key"] for r in rows], [["as-const", PAGE, n] for n in names])
        self.assertEqual([r["line"] for r in rows], [1, 1, 2, 2, 2, 3, 3, 4, 4, 5])

    def test_explicit_types_assertions_and_other_expressions(self):
        self.write(PAGE, """const ORBIT_A: number = 42;
            const ORBIT_B = [1] as const;
            const ORBIT_C = ({a: 0} as const) satisfies Spec;
            const ORBIT_D = {a: 0} satisfies Spec;
            const ORBIT_E = 12 as number;
            const ORBIT_F = (<const>['night']);
            const ORBIT_G = 1 + 2, ORBIT_H = make(), ORBIT_I = `a${x}`;
            const ORBIT_J = -x, ORBIT_K = null, ORBIT_L = 2n;
            const {x: ORBIT_M} = {x:1}; const [ORBIT_N] = [1];
            const _SKY = 3, sky = 9, A_b = 5, A$ = 0;
            function exposure() {const ORBIT_O = 7;}
            { const ORBIT_P = 0; }
            namespace Field {export const ORBIT_Q = 1;}
            let ORBIT_R = 1; var ORBIT_S = 3; declare const ORBIT_T: 3;
            for (const ORBIT_U of [1]) {}""")
        self.assertEqual(self.run_check(code=0), [])

    def test_source_types_and_tests(self):
        wanted = ["sky/visible.tsx", "sky/fields.test.ts", "sky/survey.spec.mts", "sky/panel.cts",
                  "sky/scopes.test.tsx", "sky/stub.fake.ts"]
        for path in wanted + ["sky/old.js", "sky/legacy.cjs", "sky/glyph.jsx", "sky/legacy.mjs",
                              "sky/sky.d.ts", "sky/sky.d.mts", "sky/panel.d.cts"]:
            self.write("src/" + path, "export const SUN_RING = 1;")
        rows = self.run_check()
        self.assertCountEqual([r["file"] for r in rows], ["src/" + p for p in wanted])

    def test_opt_in_and_validation(self):
        self.write(PAGE, "export const BLUE_STAR = 9;")
        self.assertEqual(self.run_check(policy=LAYERS, code=0), [])
        status = self.run_check("--status", code=0)
        self.assertEqual([r for r, level in status["severity"].items() if level != "off"], ["as-const"])
        for policy in [{"source": "src"}, {"source": "src", "severity": {"as-const": "off"}},
                       {"source": "src", "severity": {"as-const": "warn", "dependency": "error"}},
                       {"source": "src", "layers": {}, "severity": {"as-const": "error"}}]:
            self.run_check(policy=policy, code=2)
        rows = self.run_check(policy={"sources": ["src/sky"], "severity": {"as-const": "warn"}}, code=0)
        self.assertEqual([(r["severity"], r["file"]) for r in rows], [("warn", PAGE)])

    def test_excluded_test_files_do_not_gain_import_checks(self):
        self.write("src/sky/trial.test.ts", 'import "../atlas/base.ts"; const NIGHT_BAND = "red";')
        self.write("src/atlas/base.ts", "export {};")
        policy = LAYERS | {"severity": {"as-const": "error"}}
        self.assertEqual([r["rule"] for r in self.run_check(policy=policy)], ["as-const"])
        self.assertCountEqual([r["rule"] for r in self.run_check("--include-tests", policy=policy)],
                              ["dependency", "as-const"])

    def test_resolver_is_optional_but_syntax_is_not(self):
        self.write("tsconfig.json", '{"extends": "./missing.json"}')
        self.write("package.json", "invalid package file")
        self.write(PAGE, 'import "@/not-built"; export const SUN_SPOT = 2;')
        self.write("src/sky/broken.js", "const RING = ;")
        self.assertEqual([r["key"] for r in self.run_check()], [["as-const", PAGE, "SUN_SPOT"]])
        self.write(PAGE, "const BROKEN = ;")
        self.assertIn("observation.ts", self.run_check(code=2))

    def test_switching_on_dependency_restores_fatal_errors(self):
        self.write(PAGE, 'import "@/missing"; export const MARS_AXES = 4;')
        self.write("tsconfig.json", '{"compilerOptions":{"paths":{"@/*":["./src/*"]}}}')
        status = self.run_check("--status", policy=LAYERS, code=0)
        flags = dict.fromkeys(status["severity"], "off")
        self.assertEqual(self.run_check(policy=LAYERS | {"severity": flags}, code=0), [])
        flags["as-const"] = "error"
        self.assertEqual([r["rule"] for r in self.run_check(policy=LAYERS | {"severity": flags})], ["as-const"])
        flags["dependency"] = "error"
        self.assertIn("@/missing", self.run_check(policy=LAYERS | {"severity": flags}, code=2))

    def test_unbuilt_workspace_only_blocks_import_checks(self):
        self.write("package.json", '{"workspaces":["packages/*"]}')
        self.write("packages/camera/package.json", '{"name":"@sky/camera","main":"dist/index.js"}')
        self.write(PAGE, 'import "@sky/camera"; const CAMERA_PHASE = 1;')
        self.assertEqual([r["key"] for r in self.run_check()], [["as-const", PAGE, "CAMERA_PHASE"]])
        self.assertIn("@sky/camera", self.run_check(policy=LAYERS, code=2))

    def test_no_resolution_for_non_import_advisory(self):
        self.write(PAGE, 'import "@/missing"; export const X = 2;')
        status = self.run_check("--status", policy=LAYERS, code=0)
        flags = dict.fromkeys(status["severity"], "off")
        flags["complex-function"] = "warn"
        self.assertEqual(self.run_check(policy=LAYERS | {"severity": flags}, code=0), [])

    def test_staged_uses_names_and_index(self):
        self.git("init", "-q", "-b", "trunk", "--template=")
        original = 'import "@/missing"; export const RED_GIANT = 1;\n'
        path = "src/sky/image.test.ts"
        self.write(path, original)
        self.git("add", "src")
        self.git("-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "Start")
        policy = ONLY | {"scope": {"as-const": "new"}}
        self.write(path, "// moved\n" + original)
        self.git("add", path)
        self.assertEqual(self.run_check("--staged", policy=policy, code=0), [])
        self.write(path, original.replace("RED_GIANT", "BLUE_GIANT"))
        self.git("add", path)
        self.write(path, original)
        self.assertEqual([r["key"] for r in self.run_check("--staged", policy=policy)],
                         [["as-const", path, "BLUE_GIANT"]])
        self.git("add", path)
        self.write(path, original + "const SECOND_SCAN = -3;")
        self.assertEqual(self.run_check("--staged", policy=policy, code=0), [])

    def test_branch_missing_one_optional_const_source(self):
        profile = {"sources": ["src", "observatory"], "severity": {"as-const": "error"}}
        clean = self.run_cli(policy=profile)
        self.assertEqual(clean.stdout, "")
        self.assert_missing_warning(clean, "observatory")
        self.write(PAGE, "const NEW_ORBIT = 3;")
        result = self.run_cli("--json", policy=profile, code=1)
        self.assert_missing_warning(result, "observatory")
        self.assertEqual([r["key"] for r in json.loads(result.stdout)], [["as-const", PAGE, "NEW_ORBIT"]])

    def test_misspelled_sources_warn_once_and_keep_status_machine_readable(self):
        missing = ["apps/viewre", "libs/optcis"]
        profile = {"sources": ["src", *missing], "severity": {"as-const": "error"}}
        self.write("apps/viewer/index.ts", "export {};")
        self.write("libs/optics/index.ts", "export {};")
        result = self.run_cli("--full", "--json", policy=profile)
        self.assert_missing_warning(result, *missing)
        self.assertEqual(json.loads(result.stdout), [])
        self.write(PAGE, "const BROKEN = ;")  # Status must not parse sources.
        plain = self.run_cli("--status", policy=profile)
        detail = self.run_cli("--status", "--json", policy=profile)
        for result in (plain, detail):
            self.assert_missing_warning(result, *missing)
        status = json.loads(detail.stdout)
        self.assertEqual(status["missingSources"], missing)
        self.assertEqual(json.loads(plain.stdout), status["severity"])

    def test_missing_sources_use_index_for_staged_and_working_tree_for_status(self):
        profile = {"sources": ["src", "charts"], "severity": {"as-const": "error"}}
        self.git("init", "-q", "-b", "trunk", "--template=")
        self.write("charts-old/view.ts", "export {};")
        self.git("add", "src", "charts-old")
        self.git("-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "Start")
        self.write("charts/view.ts", "export {};")
        staged = self.run_cli("--staged", "--json", policy=profile)
        self.assert_missing_warning(staged, "charts")
        self.assertEqual(json.loads(staged.stdout), [])
        self.assertEqual(self.run_check("--status", policy=profile, code=0)["missingSources"], [])
        self.assertEqual(self.run_cli("--base", "trunk", policy=profile).stderr, "")
        self.git("add", "charts")
        (self.root / "charts").rename(self.root / "draft")
        self.assertEqual(self.run_cli("--staged", policy=profile).stderr, "")
        self.assertEqual(self.run_check("--status", policy=profile, code=0)["missingSources"], ["charts"])

    def test_required_invalid_or_empty_sources_still_fail(self):
        profile = {"sources": ["src", "observatory"], "severity": {"as-const": "error"}}
        self.run_check(policy=profile | {"sources": ["absent"]}, code=2)
        self.run_check(policy=profile | {"sources": ["absent", "missing"]}, code=2)
        self.run_check(policy=profile | {"layers": {"src": [], "observatory": []}}, code=2)
        self.write("observatory/notes.txt", "No code")
        self.run_check(policy=profile, code=2)
        (self.root / "observatory").rename(self.root / "notes")
        (self.root / "observatory").symlink_to("missing")
        self.run_check(policy=profile, code=2)
