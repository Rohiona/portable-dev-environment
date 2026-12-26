"""CLI round trip for Terraform-only and mixed snapshots, with no reviewer or provider."""

from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli
from prreview.terraform import analyze


BASE = """variable "route" { default = "" }
resource "alarm" "one" {
  count = var.route != "" ? 1 : 0
  target = var.route
  repeat = true
}
resource "alarm" "two" {
  count = var.route != "" ? 1 : 0
  target = var.route
  repeat = true
}
"""
CALL = """module "queue" {
  source = "../queue"
  addr = var.route
}
"""
ITEM = """variable "addr" { default = null }
resource "alarm" "three" {
  target = var.addr != null ? [var.addr] : []
  recovery = var.addr != null ? [var.addr] : []
  repeat = true
}
"""
PRE = {"prod/main.tf": BASE}
POST = {"prod/main.tf": BASE + CALL, "queue/main.tf": ITEM}


class Sources(unittest.TestCase):
    def test_guard_compared_only_for_corresponding_input(self):
        plain = ITEM.replace("var.addr != null ? [var.addr] : []", "var.addr")
        unrelated = plain.replace("target = var.addr", "target = var.enabled ? var.addr : null")
        result = analyze(PRE, {**POST, "queue/main.tf": unrelated})
        self.assertEqual(result["metrics"]["origins"], 1)
        self.assertIn("count", result["notes"][0])
        gated = plain.replace("target = ", "count = var.addr != null ? 1 : 0\n  target = ")
        result = analyze(PRE, {**POST, "queue/main.tf": gated})
        self.assertEqual(result["metrics"]["conditions"], 1)
        self.assertEqual(result["metrics"]["origins"], 0)

    def test_same_name_in_other_directory_is_independent(self):
        self.assertFalse(
            analyze(PRE, {**PRE, "other/main.tf": ITEM.replace("addr", "route")})["questions"]
        )

    def test_direct_source_and_missing_attribute(self):
        x = ITEM.replace("var.addr != null ? [var.addr] : []", "var.addr").replace(
            "  repeat = true", ""
        )
        d = analyze(PRE, {**POST, "queue/main.tf": x})
        self.assertFalse(d["warnings"] or d["questions"])
        self.assertEqual(d["metrics"]["origins"], 1)
        self.assertIn("repeat", d["notes"][0])
        self.assertIn("count", d["notes"][0])
        self.assertIn("route", d["notes"][0])

    def test_locals_multiple_hops_and_unrelated_inline_guard(self):
        caller = CALL.replace("../queue", "../via")
        hop = "locals { pass_on = var.addr }\n" + CALL.replace("var.route", "local.pass_on")
        mixed = ITEM.replace("  repeat = true", '  repeat = var.addr != "" ? 1 : 0')
        d = analyze(
            PRE, {**POST, "prod/main.tf": BASE + caller, "via/main.tf": hop, "queue/main.tf": mixed}
        )
        (q,) = d["questions"]
        self.assertEqual([s["attribute"] for s in q["sites"]], ["target", "recovery"])
        self.assertIn("via/main.tf", q["fact"])
        self.assertIn("prod/main.tf", q["fact"])

    def test_consumer_notes_appear_and_disappear(self):
        prev = {
            "a.tf": "\n".join(
                f'resource "queue" "{i}" {{}}\nresource "graph" "{i}" {{ input = queue.{i}.name }}'
                for i in ("one", "two")
            )
        }
        now = {**prev, "b.tf": 'resource "queue" "three" {}'}
        d = analyze(prev, now)
        self.assertEqual(d["metrics"]["companions"], 1)
        self.assertIn("graph", d["notes"][0])
        now["b.tf"] += '\nresource "graph" "three" { input = queue.three.name }'
        self.assertFalse(analyze(prev, now)["notes"])

    def test_formatting_only_and_constant_values(self):
        old = {**POST, "dev/main.tf": CALL.replace("var.route", '"sensitive-example"')}
        changed = {k: v.replace(" = ", "    =   ") for k, v in old.items()}
        self.assertFalse(analyze(old, changed)["questions"])
        self.assertNotIn("sensitive-example", json.dumps(analyze(PRE, old)))

    def test_unsupported_syntax_explained(self):
        d = analyze({}, {"broken.tf": 'resource "demo" "x" {'})
        self.assertTrue(d["warnings"])
        self.assertIn("broken.tf", d["warnings"][0])
        self.assertFalse(d["questions"] or d["notes"])

    def test_cyclic_local_does_not_hang(self):
        cyclic = 'locals { loop = local.loop }\noutput "x" {value=local.loop != ""}'
        self.assertTrue(analyze({}, {"x.tf": cyclic})["warnings"])


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="tf-compare-")
        self.addCleanup(tmp.cleanup)
        cli.REPO = Path(tmp.name) / "repo"
        cli.RUNS = Path(tmp.name) / "results"
        cli.REPO.mkdir()
        cli.git("init", "-q")
        cli.git("config", "user.name", "Local fixture")
        cli.git("config", "user.email", "offline@example.invalid")
        self.commit(PRE)

    def commit(self, tree):
        for name, text in tree.items():
            file = cli.REPO / name
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text(text)
        cli.git("add", "--", *tree.keys())
        cli.git("commit", "-q", "-m", "fixture")

    def test_cli_tracks_required_question(self):
        self.commit(POST)
        key = cli.start_again()
        self.assertIn("Terraform", cli.send("status", key))
        self.assertIn("問い1", cli.send("context", key, "questions"))
        self.assertIn("queue/main.tf", cli.send("context", key, "P1"))
        cli.send("submit", key, stdin={"about": cli.about(), "checked": ["P1"]})
        cli.send("finish", key, result=2)
        self.assertIn("問い1", cli.send("status", key))
        cli.send(
            "submit",
            key,
            stdin={"checks": [dict(id="問い1", result="未確認", note="本番で渡す値を確認する。")]},
        )
        cli.send("finish", key)
        self.assertIn("本番で渡す値", cli.send("list", key))
        self.assertFalse(json.loads(cli.send("selected", key)))

    def test_mixed_and_bad_input_keep_packets(self):
        self.commit({**POST, "src/app.ts": "export function compute(x:number) { return x * x }"})
        key = cli.start_again()
        self.assertIn("compute", cli.send("context", key, "units"))
        self.assertIn("null", cli.send("context", key, "questions"))
        self.commit({"queue/main.tf": 'resource "demo" "broken" {'})
        key = cli.start_again()
        self.assertIn("構文", cli.send("status", key))
        self.assertIn("broken", cli.send("context", key, "P1"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
