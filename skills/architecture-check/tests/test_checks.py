"""共通アーキテクチャ検査 CLI のテスト。題材は架空の宇宙天文台（観測 sky・星図 atlas）。

例を一時リポジトリにまとめ、CLI の実行結果をクラス単位で共有する。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
CHECK = SKILL / "scripts/check.py"
CONFIG = SKILL / "examples/observatory.json"
HINT = "公開した型や契約を介して依存してください。"
FIELDS = {"rule", "file", "line", "severity", "message", "key"}


def imp(path):
    return f'import {{ thing }} from "{path}";\n'


def loop(body):
    return "export async function poll(dish: any, items: any[]) {\n  %s\n}\n" % body


def measure(body):
    return "export function measure(n: number): number {\n  let total = 0;\n" + body + "  return total;\n}\n"


TELESCOPE = "../adapters/telescope.ts"
MAIN_FILES = {
    # 許可される依存と配置
    "core/sky/star.ts": "export type Star = { name: string };\n",
    "core/common/angle.ts": "export type Angle = number;\n",
    "core/sky/orbit.ts": imp("./star.ts"),
    "core/atlas/chart.ts": imp("../common/angle.ts"),
    "core/sky/deep.field.ts": imp("./star.ts"),
    "core/sector-7/beacon.ts": 'export const beacon = "pulse";\n',
    "app/tasks/sky/track.ts": 'export const track = "tracking";\n',
    "app/contracts/platform/clock.ts": "export type Clock = { now(): number };\n",
    "app/contracts/sky/lens-port.ts": imp("../platform/clock.ts"),
    "app/actions/sky/observe.ts": imp("../../../core/sky/star.ts") + imp("../../tasks/sky/track.ts")
    + imp("../../contracts/platform/clock.ts"),
    "views/panel.ts": imp("../app/actions/sky/observe.ts") + imp("nebula-kit") + imp("@orbit/lens") + imp("node:path"),
    "adapters/telescope.ts": imp("../app/contracts/sky/lens-port.ts"),
    "boot/main.ts": imp("../views/panel.ts") + imp(TELESCOPE) + imp("../core/sky/star.ts"),
    "views/unwritten.ts": imp("../core/sky/not-written-yet.ts"),
    # dependency
    "core/sky/upward.ts": "// 星から画面へは依存できない\n" + imp("../../views/panel.ts"),
    "app/actions/sky/chain.ts": imp("./observe.ts"),
    "app/tasks/sky/relay.ts": imp("./track.ts"),
    "app/tasks/sky/climb.ts": imp("../../actions/sky/observe.ts"),
    "adapters/shortcut.ts": imp("../app/actions/sky/observe.ts"),
    "views/reexport.ts": f'export {{ thing }} from "{TELESCOPE}";\n',
    "views/type-query.ts": f'export type Scope = import("{TELESCOPE}").Scope;\n',
    "views/lazy.ts": f'export const load = () => import("{TELESCOPE}");\n',
    "views/backtick.ts": f"export const load = () => import(`{TELESCOPE}`);\n",
    "views/side-effect.ts": f'import "{TELESCOPE}";\n',
    "views/absolute.ts": (
        'import "/src/adapters/telescope.ts";\n'
        'export * from "C:/station/src/adapters/telescope.ts";\n'
        'export const load = () => import("file:///station/src/adapters/telescope.ts");\n'
        r'import "\\\\station\\share\\telescope.ts";' + "\n"
    ),
    "boot/spec-user.ts": imp("../views/panel.spec.ts"),
    "views/panel.spec.ts": imp(TELESCOPE),
    "views/night.tsx": imp(TELESCOPE) + "export const chart = <svg />;\n",
    "views/display.jsx": imp(TELESCOPE) + "export const chart = <svg />;\n",
    "views/common.cjs": f'module.exports = require("{TELESCOPE}");\n',
    "views/chart.js": imp(TELESCOPE),
    "views/track.mjs": imp(TELESCOPE),
    "views/ephemeris.mts": imp(TELESCOPE),
    "views/sky.cts": f'import telescope = require("{TELESCOPE}");\n',
    "views/equals.ts": f'import scope = require("{TELESCOPE}");\n',
    "views/equals-type.ts": f'import type scope = require("{TELESCOPE}");\n',
    "boot/clock.ts": imp("../app/contracts/platform/clock.fake.js"),
    "app/contracts/platform/clock.fake.ts": "export const testTime = 1;\n",
    "views/keys.ts": (
        'export const open = () => import(part + ".ts");\n\n'
        'export const reopen = () => import(part /*same*/ +".ts");\n'
        'export const other = () => import(part + " .ts");\n'
    ),
    "boot/panels.ts": (
        "export class East { open(ok: boolean) { if (ok) return; } }\n"
        "export class West { open(ok: boolean) { if (ok) return; } }\n"
        "[1].map(v => v ? 1 : 0);\n"
        "[1] /* same */ .map(v => v ? 1 : 0);\n"
        "[2].map(v => v ? 1 : 0);\n"
    ),
    "views/ghost.ts": imp("../adapters/ghost.ts"),
    "views/two.ts": imp(TELESCOPE) + imp("./panel.ts") + imp("./panel"),
    # group-boundary
    "core/sky/peek.ts": imp("../atlas/chart.ts"),
    "core/common/leak.ts": imp("../sky/star.ts"),
    "app/actions/sky/cross.ts": imp("../../tasks/atlas/plot.ts"),
    "app/actions/sky/queue-user.ts": imp("../../tasks/platform/queue.ts"),
    "app/actions/sky/sibling.ts": imp("../atlas/survey.ts"),
    # test-dependency / unknown-layer / outside-source / extension / dynamic-import
    "views/demo.ts": imp("./panel.fake.ts"),
    "views/spec-user.ts": imp("./panel.test.ts"),
    "core/sky/borrow.ts": imp("../atlas/chart.fake.ts"),
    "views/stray.ts": imp("../lab/probe.ts"),
    "views/escape.ts": imp("../../tools/gen.ts"),
    "views/bare.ts": imp("./panel"),
    "views/js.ts": imp("./panel.js"),
    "views/escape-js.ts": imp("../../tools/gen.js"),
    "views/dyn-var.ts": "export const load = (name: string) => import(name);\n",
    "views/dyn-template.ts": "export const load = (name: string) => import(`./${name}.ts`);\n",
    # 層不明と配置違反
    "lab/probe.ts": "export const probe = 1;\n",
    "app/misc/note.ts": "export const note = 1;\n",
    "core/loose.ts": "export const loose = 1;\n",
    "core/sky/deep/nested.ts": "export const nested = 1;\n",
    "core/Sky_Map/star.ts": "export const star = 1;\n",
    "app/tasks/loose.test.ts": "export const loose = 1;\n",
    "app/contracts/Bad_Name/lens.fake.ts": "export const lens = 1;\n",
    # テストと fake
    "views/panel.test.ts": imp(TELESCOPE),
    "views/panel.fake.ts": imp(TELESCOPE),
    "views/dome.test.ts": imp("./panel.fake.ts"),
    "app/actions/sky/observe.test.ts": imp("./observe.ts"),
    "adapters/telescope.test.ts": loop("for (const item of items) { await dish.send(item); }"),
    # await-in-loop
    "adapters/loop-for.ts": loop("for (let i = 0; i < 3; i++) { await dish.read(); }"),
    "adapters/loop-for-of.ts": loop("for (const item of items) { await dish.send(item); }"),
    "adapters/loop-for-in.ts": loop("for (const key in dish) { await dish.send(key); }"),
    "adapters/loop-while.ts": loop("while (dish.busy()) { await dish.read(); }"),
    "adapters/loop-do-while.ts": loop("do { await dish.read(); } while (dish.busy());"),
    "adapters/loop-for-await.ts": loop("for await (const frame of dish.stream()) { items.push(frame); }"),
    "adapters/loop-nested.ts": loop("for (const row of items) { for (const cell of row) { await dish.send(cell); } }"),
    "adapters/ok-callback.ts": loop("for (const item of items) { dish.queue(async () => { await dish.send(item); }); }"),
    "adapters/ok-initializer.ts": loop("for (let i = await dish.read(); i < 3; i++) { dish.mark(i); }"),
    "adapters/ok-target.ts": loop("for (const item of await dish.list()) { dish.mark(item); }"),
    "views/loop-view.ts": loop("for (const item of items) { await dish.send(item); }"),
}

FLAT_IFS = "".join(f"  if (n === {i}) total += {i};\n" for i in range(10))
NESTED_IFS = (
    "  if (n > 1) {\n    if (n > 2) {\n      if (n > 3) {\n        if (n > 4) {\n"
    "          total += 1;\n        }\n      }\n    }\n  }\n"
)
PADDING = "".join(f"  total += {i};\n" for i in range(45))
SWITCH = "  switch (n) {\n" + "".join(f"    case {i}: total += {i}; break;\n" for i in range(10)) + "  }\n"
BRANCHING_ENTRY = "export function launch(mode: string) {\n  if (mode === 'night') {\n    return 'open';\n  }\n  return 'closed';\n}\n"
READ_ONCE = "export function %s(clock: { now(): number }) {\n  return clock.now();\n}\n"
READ_TWICE = "export function stamp(clock: { now(): number }) {\n  const opened = clock.now();\n  return clock.now() - opened;\n}\n"
WARN_FILES = {
    "views/tangled.ts": measure(FLAT_IFS + NESTED_IFS),
    "views/long-and-branchy.ts": measure(PADDING + FLAT_IFS),
    "views/long-and-deep.ts": measure(PADDING + NESTED_IFS),
    "views/only-branchy.ts": measure(FLAT_IFS),
    "views/only-long.ts": measure(PADDING),
    "views/switch-and-deep.ts": measure(SWITCH + NESTED_IFS),
    "views/huge.ts": "".join(f"export const tile{i} = {i};\n" for i in range(300)),
    "app/actions/sky/many.ts": "".join(f'import type {{ Lens{i} }} from "../../contracts/sky/lens{i}.ts";\n' for i in range(4)) + PADDING * 6,
    "adapters/large.ts": 'import { x, y, z, distance } from "../core/sky/star.ts";\n' + PADDING * 6,
    "boot/launch.ts": BRANCHING_ENTRY,
    "boot/settings.ts": BRANCHING_ENTRY,
    "app/actions/sky/stamp.ts": READ_TWICE,
    "app/actions/sky/single.ts": READ_ONCE % "single",
    "app/actions/sky/split.ts": READ_ONCE % "opened" + READ_ONCE % "closed",
}


def make_root(case, files):
    """一時リポジトリを作り、root/src 配下に TS ファイルを書き出す。"""
    tmp = tempfile.TemporaryDirectory()
    case.addClassCleanup(tmp.cleanup)
    root = Path(tmp.name)
    for name, text in files.items():
        path = root / "src" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def run_check(root, *flags, config=CONFIG):
    command = [sys.executable, str(CHECK), str(root), "--config", str(config), *flags]
    return subprocess.run(command, capture_output=True, text=True)


def hits(found, name):
    return sorted((f["rule"], f["line"]) for f in found if f["file"] == "src/" + name)


def rules(found, name):
    return sorted(f["rule"] for f in found if f["file"] == "src/" + name)


class MainRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = make_root(cls, MAIN_FILES)
        cls.proc = run_check(root, "--json")
        cls.found = json.loads(cls.proc.stdout)
        cls.with_tests = json.loads(run_check(root, "--json", "--include-tests").stdout)

    def at(self, name):
        return hits(self.found, name)

    def rules_at(self, name):
        return rules(self.found, name)

    # --- 出力形式 ---
    def test_errors_exit_with_1(self):
        self.assertEqual(self.proc.returncode, 1)

    def test_every_finding_has_the_agreed_fields(self):
        for finding in self.found:
            self.assertEqual(set(finding), FIELDS)

    def test_files_are_posix_paths_under_src(self):
        for finding in self.found:
            self.assertTrue(finding["file"].startswith("src/") and "\\" not in finding["file"], finding["file"])

    def test_key_starts_with_rule_and_file(self):
        for finding in self.found:
            self.assertEqual(finding["key"][:2], [finding["rule"], finding["file"]])
            self.assertTrue(all(isinstance(part, str) for part in finding["key"]))

    def test_dependency_is_error_with_hint(self):
        finding = next(f for f in self.found if f["file"] == "src/core/sky/upward.ts")
        self.assertEqual(finding["severity"], "error")
        self.assertIn(HINT, finding["message"])

    # --- 許可される依存 ---
    def test_same_group_import_is_allowed(self):
        self.assertEqual(self.at("core/sky/orbit.ts"), [])

    def test_shared_common_import_is_allowed(self):
        self.assertEqual(self.at("core/atlas/chart.ts"), [])

    def test_dotted_file_name_is_allowed(self):
        self.assertEqual(self.at("core/sky/deep.field.ts"), [])

    def test_group_name_with_digit_is_allowed(self):
        self.assertEqual(self.at("core/sector-7/beacon.ts"), [])

    def test_action_may_use_core_tasks_and_shared_contract(self):
        self.assertEqual(self.at("app/actions/sky/observe.ts"), [])

    def test_contract_may_use_shared_platform(self):
        self.assertEqual(self.at("app/contracts/sky/lens-port.ts"), [])

    def test_external_packages_are_ignored(self):
        self.assertEqual(self.at("views/panel.ts"), [])

    def test_adapter_may_use_contract(self):
        self.assertEqual(self.at("adapters/telescope.ts"), [])

    def test_boot_may_use_every_layer(self):
        self.assertEqual(self.at("boot/main.ts"), [])

    def test_missing_target_file_is_not_checked(self):
        self.assertEqual(self.at("views/unwritten.ts"), [])

    # --- dependency ---
    def test_core_to_views_is_dependency(self):
        self.assertEqual(self.at("core/sky/upward.ts"), [("dependency", 2)])

    def test_action_to_action_is_dependency(self):
        self.assertEqual(self.at("app/actions/sky/chain.ts"), [("dependency", 1)])

    def test_task_to_task_is_dependency(self):
        self.assertEqual(self.at("app/tasks/sky/relay.ts"), [("dependency", 1)])

    def test_task_to_action_is_dependency(self):
        self.assertEqual(self.at("app/tasks/sky/climb.ts"), [("dependency", 1)])

    def test_adapter_to_action_is_dependency(self):
        self.assertEqual(self.at("adapters/shortcut.ts"), [("dependency", 1)])

    def test_export_from_is_checked(self):
        self.assertEqual(self.at("views/reexport.ts"), [("dependency", 1)])

    def test_type_import_is_checked(self):
        self.assertEqual(self.at("views/type-query.ts"), [("dependency", 1)])

    def test_literal_dynamic_import_is_checked(self):
        self.assertEqual(self.at("views/lazy.ts"), [("dependency", 1)])

    def test_backtick_without_expression_is_checked(self):
        self.assertEqual(self.at("views/backtick.ts"), [("dependency", 1)])

    def test_side_effect_import_is_checked(self):
        self.assertEqual(self.at("views/side-effect.ts"), [("dependency", 1)])

    def test_import_equals_and_type_import_equals(self):
        for name in ("views/equals.ts", "views/equals-type.ts"):
            with self.subTest(name=name):
                self.assertEqual(self.at(name), [("dependency", 1)])

    def test_source_extensions_do_not_skip_forbidden_dependencies(self):
        for name in ("night.tsx", "display.jsx", "chart.js", "track.mjs", "common.cjs", "ephemeris.mts", "sky.cts"):
            with self.subTest(name=name):
                self.assertEqual(self.at("views/" + name), [("dependency", 1)])

    def test_absolute_imports_are_not_external_packages(self):
        self.assertEqual(self.at("views/absolute.ts"), [("absolute-import", n) for n in range(1, 5)])

    def test_spec_is_test_code_in_both_directions(self):
        self.assertEqual(self.at("boot/spec-user.ts"), [("test-dependency", 1)])
        self.assertEqual(self.at("views/panel.spec.ts"), [])
        self.assertEqual(hits(self.with_tests, "views/panel.spec.ts"), [("dependency", 1)])

    def test_compiled_extension_cannot_pull_in_a_fake_from_boot(self):
        self.assertEqual(self.at("boot/clock.ts"), [("extension", 1)])

    def test_dynamic_import_keys_ignore_layout_but_keep_string_content(self):
        keys = [r["key"] for r in self.found if r["file"] == "src/views/keys.ts"]
        self.assertEqual(len(keys), 3)
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[0], keys[2])

    def test_method_and_callback_keys_are_stable_and_keep_duplicates(self):
        keys = [r["key"] for r in self.found if r["file"] == "src/boot/panels.ts"]
        self.assertEqual(len(keys), 5)
        self.assertEqual(keys[0][2:], ["East", "open"])
        self.assertEqual(keys[1][2:], ["West", "open"])
        self.assertEqual(keys[2], keys[3])
        self.assertNotEqual(keys[2], keys[4])

    def test_forbidden_direction_to_missing_file_is_dependency(self):
        self.assertEqual(self.at("views/ghost.ts"), [("dependency", 1)])

    def test_each_violation_reports_its_own_line(self):
        self.assertEqual(self.at("views/two.ts"), [("dependency", 1), ("extension", 3)])

    # --- group-boundary ---
    def test_other_core_group_is_group_boundary(self):
        self.assertEqual(self.at("core/sky/peek.ts"), [("group-boundary", 1)])

    def test_common_to_other_core_group_is_group_boundary(self):
        self.assertEqual(self.at("core/common/leak.ts"), [("group-boundary", 1)])

    def test_other_group_across_app_layers_is_group_boundary(self):
        self.assertEqual(self.at("app/actions/sky/cross.ts"), [("group-boundary", 1)])

    def test_tasks_platform_is_not_shared(self):
        self.assertEqual(self.at("app/actions/sky/queue-user.ts"), [("group-boundary", 1)])

    def test_group_boundary_wins_over_dependency(self):
        self.assertEqual(self.at("app/actions/sky/sibling.ts"), [("group-boundary", 1)])

    # --- test-dependency / unknown-layer / outside-source / extension / dynamic-import ---
    def test_production_importing_fake_is_test_dependency(self):
        self.assertEqual(self.at("views/demo.ts"), [("test-dependency", 1)])

    def test_production_importing_test_is_test_dependency(self):
        self.assertEqual(self.at("views/spec-user.ts"), [("test-dependency", 1)])

    def test_test_dependency_wins_over_group_boundary(self):
        self.assertEqual(self.at("core/sky/borrow.ts"), [("test-dependency", 1)])

    def test_import_of_unknown_layer_is_unknown_layer(self):
        self.assertEqual(self.at("views/stray.ts"), [("unknown-layer", 1)])

    def test_import_outside_source_is_outside_source(self):
        self.assertEqual(self.at("views/escape.ts"), [("outside-source", 1)])

    def test_relative_import_without_extension_is_extension(self):
        self.assertEqual(self.at("views/bare.ts"), [("extension", 1)])

    def test_relative_import_with_js_is_extension(self):
        self.assertEqual(self.at("views/js.ts"), [("extension", 1)])

    def test_extension_wins_over_outside_source(self):
        self.assertEqual(self.at("views/escape-js.ts"), [("extension", 1)])

    def test_dynamic_import_of_variable_is_dynamic_import(self):
        self.assertEqual(self.at("views/dyn-var.ts"), [("dynamic-import", 1)])

    def test_dynamic_import_of_template_expression_is_dynamic_import(self):
        self.assertEqual(self.at("views/dyn-template.ts"), [("dynamic-import", 1)])

    # --- 層不明と配置 ---
    def test_file_outside_layers_is_unknown_layer(self):
        self.assertEqual(self.rules_at("lab/probe.ts"), ["unknown-layer"])

    def test_file_under_undefined_app_layer_is_unknown_layer(self):
        self.assertEqual(self.rules_at("app/misc/note.ts"), ["unknown-layer"])

    def test_file_directly_under_grouped_layer_is_placement(self):
        self.assertEqual(self.rules_at("core/loose.ts"), ["placement"])

    def test_file_nested_below_group_is_placement(self):
        self.assertEqual(self.rules_at("core/sky/deep/nested.ts"), ["placement"])

    def test_non_kebab_group_name_is_placement(self):
        self.assertEqual(self.rules_at("core/Sky_Map/star.ts"), ["placement"])

    def test_test_file_placement_is_checked(self):
        self.assertEqual(self.rules_at("app/tasks/loose.test.ts"), ["placement"])

    def test_fake_file_placement_is_checked(self):
        self.assertEqual(self.rules_at("app/contracts/Bad_Name/lens.fake.ts"), ["placement"])

    # --- テストと fake ---
    def test_test_dependencies_are_skipped_by_default(self):
        self.assertEqual(self.at("views/panel.test.ts"), [])

    def test_fake_dependencies_are_skipped_by_default(self):
        self.assertEqual(self.at("views/panel.fake.ts"), [])

    def test_include_tests_checks_test_dependencies(self):
        self.assertEqual(hits(self.with_tests, "views/panel.test.ts"), [("dependency", 1)])

    def test_include_tests_allows_same_layer_implementation(self):
        self.assertEqual(hits(self.with_tests, "app/actions/sky/observe.test.ts"), [])

    def test_include_tests_allows_test_to_import_fake(self):
        self.assertEqual(hits(self.with_tests, "views/dome.test.ts"), [])

    def test_loop_in_test_is_allowed_even_with_include_tests(self):
        self.assertEqual(self.at("adapters/telescope.test.ts"), [])
        self.assertEqual(hits(self.with_tests, "adapters/telescope.test.ts"), [])

    # --- await-in-loop ---
    def test_await_in_for_loop(self):
        self.assertEqual(self.rules_at("adapters/loop-for.ts"), ["await-in-loop"])

    def test_await_in_for_of_loop(self):
        self.assertEqual(self.rules_at("adapters/loop-for-of.ts"), ["await-in-loop"])

    def test_await_in_for_in_loop(self):
        self.assertEqual(self.rules_at("adapters/loop-for-in.ts"), ["await-in-loop"])

    def test_await_in_while_loop(self):
        self.assertEqual(self.rules_at("adapters/loop-while.ts"), ["await-in-loop"])

    def test_await_in_do_while_loop(self):
        self.assertEqual(self.rules_at("adapters/loop-do-while.ts"), ["await-in-loop"])

    def test_for_await_loop(self):
        self.assertEqual(self.rules_at("adapters/loop-for-await.ts"), ["await-in-loop"])

    def test_nested_loops_report_only_the_outermost(self):
        self.assertEqual(self.rules_at("adapters/loop-nested.ts"), ["await-in-loop"])

    def test_await_in_another_function_inside_loop_is_allowed(self):
        self.assertEqual(self.at("adapters/ok-callback.ts"), [])

    def test_await_only_in_for_initializer_is_allowed(self):
        self.assertEqual(self.at("adapters/ok-initializer.ts"), [])

    def test_await_fetching_loop_target_once_is_allowed(self):
        self.assertEqual(self.at("adapters/ok-target.ts"), [])

    def test_await_in_loop_outside_adapters_is_allowed(self):
        self.assertEqual(self.at("views/loop-view.ts"), [])


class ResponsibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = make_root(cls, WARN_FILES)
        cls.proc = run_check(root, "--json")
        cls.found = json.loads(cls.proc.stdout)
        cls.everything = json.loads(run_check(root, "--json", "--all").stdout)

    def rules_at(self, name):
        return rules(self.found, name)

    def test_warnings_only_exit_with_0(self):
        self.assertEqual(self.proc.returncode, 0)

    def test_responsibility_findings_are_warnings(self):
        self.assertEqual({f["severity"] for f in self.found}, {"warn"})

    def test_branches_and_nesting_make_complex_function(self):
        self.assertEqual(hits(self.found, "views/tangled.ts"), [("complex-function", 1)])

    def test_lines_and_branches_make_complex_function(self):
        self.assertEqual(self.rules_at("views/long-and-branchy.ts"), ["complex-function"])

    def test_lines_and_nesting_make_complex_function(self):
        self.assertEqual(self.rules_at("views/long-and-deep.ts"), ["complex-function"])

    def test_single_branch_signal_is_silent_by_default(self):
        self.assertEqual(self.rules_at("views/only-branchy.ts"), [])

    def test_single_length_signal_is_silent_by_default(self):
        self.assertEqual(self.rules_at("views/only-long.ts"), [])

    def test_switch_counts_as_one_branch(self):
        self.assertEqual(self.rules_at("views/switch-and-deep.ts"), [])

    def test_all_reports_single_weak_signal(self):
        self.assertIn("complex-function", rules(self.everything, "views/only-branchy.ts"))

    def test_file_length_alone_needs_all(self):
        self.assertEqual(self.rules_at("views/huge.ts"), [])
        self.assertEqual(rules(self.everything, "views/huge.ts"), ["large-file"])

    def test_long_file_using_many_contracts(self):
        self.assertEqual(self.rules_at("app/actions/sky/many.ts"), ["large-file"])

    def test_long_file_importing_many_core_values(self):
        self.assertEqual(self.rules_at("adapters/large.ts"), ["large-file"])

    def test_branch_in_boot_function_is_entry_branch(self):
        self.assertEqual(self.rules_at("boot/launch.ts"), ["entry-branch"])

    def test_ignored_boot_file_may_branch(self):
        self.assertEqual(self.rules_at("boot/settings.ts"), [])

    def test_two_clock_reads_in_one_action_is_clock_read(self):
        self.assertEqual(self.rules_at("app/actions/sky/stamp.ts"), ["clock-read"])

    def test_single_clock_read_is_allowed(self):
        self.assertEqual(self.rules_at("app/actions/sky/single.ts"), [])

    def test_clock_reads_in_separate_functions_are_allowed(self):
        self.assertEqual(self.rules_at("app/actions/sky/split.ts"), [])


class ExitCodeAndConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        calm = make_root(cls, {"core/sky/star.ts": MAIN_FILES["core/sky/star.ts"]})
        cls.silent = run_check(calm)
        cls.broken_source = run_check(make_root(cls, {"views/collapse.ts": "export function collapse() {\n  const note = `never closed\n"}), "--json")
        bad_config = calm / "broken.json"
        bad_config.write_text("{ not json", encoding="utf-8")
        cls.broken_config = run_check(calm, "--json", config=bad_config)
        # 規則ごとの severity 上書き：dependency を warn に、clock-read を error にする
        settings = json.loads(CONFIG.read_text(encoding="utf-8"))
        settings["severity"].update({"dependency": "warn", "clock-read": "error"})
        swapped = make_root(cls, {"views/reexport.ts": MAIN_FILES["views/reexport.ts"], "app/actions/sky/stamp.ts": READ_TWICE})
        swapped_config = swapped / "swapped.json"
        swapped_config.write_text(json.dumps(settings), encoding="utf-8")
        cls.override = run_check(swapped, "--json", config=swapped_config)
        cls.overridden = {f["rule"]: f["severity"] for f in json.loads(cls.override.stdout)}

    def test_clean_run_without_json_is_silent(self):
        self.assertEqual((self.silent.returncode, self.silent.stdout), (0, ""))

    def test_unparsable_source_exits_with_2_and_stderr(self):
        self.assertEqual(self.broken_source.returncode, 2)
        self.assertTrue(self.broken_source.stderr.strip())

    def test_broken_config_exits_with_2_and_stderr(self):
        self.assertEqual(self.broken_config.returncode, 2)
        self.assertTrue(self.broken_config.stderr.strip())

    def test_severity_override_can_demote_dependency(self):
        self.assertEqual(self.overridden["dependency"], "warn")

    def test_severity_override_can_promote_clock_read(self):
        self.assertEqual(self.overridden["clock-read"], "error")

    def test_promoted_rule_makes_exit_code_1(self):
        self.assertEqual(self.override.returncode, 1)


class ResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = make_root(cls, {
            "views/board.tsx": (
                'import "./clock.fake";\n'
                'export * from "./plot.spec";\n'
                'export const load = () => import("./notes.test");\n'
                'import "./glow";\n'
                'import "./glow.js";\n'
                'import "./sky";\n'
                'export const view = <div />;\n'
            ),
            "views/clock.fake.ts": "export const clock = 0;",
            "views/plot.spec.tsx": "export const plot = <div />;",
            "views/notes.test.js": "export const notes = [];",
            "views/glow.ts": "export const glow = true;",
            "views/sky/index.ts": "export const sky = [];",
            "views/tracker.cjs": 'module.exports = require("./clock.fake");',
            "views/glow.fake.tsx": imp(TELESCOPE),
            "views/signals.ts": imp("./glow.fake.js"),
            "views/ok.ts": imp("rxjs") + imp("@observatory/sky"),
        })

    def check_with(self, **settings):
        config = json.loads(CONFIG.read_text(encoding="utf-8")) | settings
        path = self.root / "policy.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        result = run_check(self.root, "--json", config=path)
        self.assertEqual(result.returncode, 1, result.stderr)
        return json.loads(result.stdout)

    def test_omitted_extension_cannot_hide_test_code(self):
        for severity in ("warn", "off"):
            with self.subTest(severity=severity):
                found = self.check_with(severity={"extension": severity})
                actual = [r for r in found if r["rule"] == "test-dependency"]
                self.assertEqual(hits(actual, "views/board.tsx"), [("test-dependency", n) for n in (1, 2, 3)])
                self.assertEqual([r["key"][-1] for r in actual if r["file"].endswith("board.tsx")],
                                 ["views/clock.fake.ts", "views/plot.spec.tsx", "views/notes.test.js"])
                self.assertEqual(rules(actual, "views/tracker.cjs"), ["test-dependency"])
                self.assertEqual(rules(actual, "views/signals.ts"), ["test-dependency"])
                self.assertEqual(rules(found, "views/ok.ts"), [])
                self.assertEqual(rules(found, "views/glow.fake.tsx"), [])
                self.assertEqual(sum(r["rule"] == "extension" for r in found), 8 if severity == "warn" else 0)

    def test_project_patterns_add_to_default_test_names(self):
        found = self.check_with(severity={"extension": "off"}, testPatterns=["views/sky/*"])
        entries = [item for item in found if item["file"] == "src/views/board.tsx"]
        self.assertEqual([r["line"] for r in entries], [1, 2, 3, 6])
        self.assertEqual(entries[-1]["key"][-1], "views/sky/index.ts")

    def test_malformed_tsx_stops_the_whole_check(self):
        root = make_root(type(self), {"views/ok.ts": "export {};", "views/bad.tsx": "const v = <div>"})
        result = run_check(root, "--json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("bad.tsx", result.stderr)
        self.assertEqual(result.stdout, "")


class LocalPolicyTests(unittest.TestCase):
    """A second layout with no dependency on the example's layer or source names."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        for directory in ("lib/ink", "lib/paper", ".local-tools"):
            (cls.root / directory).mkdir(parents=True)
        (cls.root / "lib/ink/pen.ts").write_text(
            'import "../paper/page.ts";\nimport "../paper/./page.ts";\n', encoding="utf-8"
        )
        (cls.root / "lib/paper/page.ts").write_text("export const page = 1;", encoding="utf-8")
        cls.policy = {"source": "lib", "layers": {"ink": [], "paper": ["ink"]}}
        cls.config = cls.root / ".local-tools/architecture.json"

    def invoke(self, options, *flags):
        self.config.write_text(json.dumps(self.policy | options), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(CHECK), *flags], cwd=self.root, text=True, capture_output=True
        )

    def test_duplicate_references_keep_their_own_locations_and_same_key(self):
        result = self.invoke({}, "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        findings = json.loads(result.stdout)
        self.assertEqual([item["line"] for item in findings], [1, 2])
        key = ["dependency", "lib/ink/pen.ts", "paper/page.ts"]
        self.assertEqual([item["key"] for item in findings], [key, key])

    def test_nested_layer_has_priority_in_both_directions(self):
        root = make_root(type(self), {
            "app/page.ts": imp("./contracts/lens.ts"),
            "app/contracts/lens.ts": imp("../page.ts"),
            "app/contracts/sub/ok.ts": imp("../lens.ts"),
        })
        cfg = root / "nested.json"
        cfg.write_text(json.dumps({
            "source": "src",
            "layers": {"app": ["app/contracts"], "app/contracts": ["app/contracts"]},
        }), encoding="utf-8")
        result = run_check(root, "--json", config=cfg)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual([r["key"] for r in json.loads(result.stdout)],
                         [["dependency", "src/app/contracts/lens.ts", "app/page.ts"]])

    def test_disabled_rule_has_no_output(self):
        result = self.invoke({"severity": {"dependency": "off"}})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_status_marks_unconfigured_checks_off(self):
        result = self.invoke({}, "--status")
        self.assertEqual(result.returncode, 0)
        status = json.loads(result.stdout)
        for rule in ("await-in-loop", "group-boundary", "placement", "entry-branch", "clock-read"):
            self.assertEqual(status[rule], "off", rule)
        self.assertEqual(status["dependency"], "error")

    def test_invalid_policy_stops_without_findings(self):
        for override in (
            {"layers": {"ink": ["unknown"]}},
            {"groups": [{"layers": ["ink"], "shared": ["paper/common"]}]},
            {"severity": {"dependency": "errror"}},
            {"severity": {"typo": "off"}},
            {"severity": {"await-in-loop": "error"}},
            {"source": "../other"},
            {"source": ".local-tools"},
        ):
            with self.subTest(override=override):
                result = self.invoke(override, "--json")
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.strip())

    def test_disabled_check_does_not_hide_a_forbidden_dependency(self):
        root = make_root(type(self), {
            "app/actions/sky/a.ts": imp("../atlas/other.ts"),
            "views/b.ts": imp("../adapters/scope.fake.ts"),
            "boot/start.ts": imp("../views/tool.fake.js"),
        })
        policy = json.loads(CONFIG.read_text(encoding="utf-8"))
        policy["severity"].update({"group-boundary": "off", "test-dependency": "warn", "extension": "off"})
        config = root / "local.json"
        config.write_text(json.dumps(policy), encoding="utf-8")
        result = run_check(root, "--json", config=config)
        self.assertEqual(result.returncode, 1)
        found = json.loads(result.stdout)
        self.assertEqual(rules(found, "app/actions/sky/a.ts"), ["dependency"])
        self.assertEqual(rules(found, "views/b.ts"), ["dependency", "test-dependency"])
        self.assertEqual(rules(found, "boot/start.ts"), ["test-dependency"])


if __name__ == "__main__":
    unittest.main()
