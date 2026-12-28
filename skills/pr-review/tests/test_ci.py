"""End to end with disposable Git inputs. No workflow or project command runs."""

from pathlib import Path
from unittest.mock import patch
import json
import shutil
import tempfile
import unittest

import test_cli as t
from prreview import ci, ci_control, evidence, snapshot
from prreview.core import load, Problem

WORKFLOW = ".github/workflows/test.yml"
LINE = f"repo/{WORKFLOW}:5"
TF_LOCK = "infra/main/.terraform.lock.hcl"
BASE = {
    TF_LOCK: b"opaque",
    "infra/.terraform-version": b"1.10.4\n",
    "infra/main/providers.tf": b"terraform {\n required_providers {\n }\n}\n",
    "package.json": b'{"name":"example"}',
    "package-lock.json": b"opaque",
}


def flow(step):
    return (
        "jobs:\n  check:\n    runs-on: ubuntu-latest\n    steps:\n      - run: " + step + "\n"
    ).encode()


INIT = "terraform -chdir=infra/main init -backend=false"


class Cases(unittest.TestCase):
    def compare(self, old, new):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        inventory = {}
        tree = {}
        for k, side in (("before", old), ("repo", new)):
            side_root = root / k
            side_root.mkdir()
            tree[k] = {}
            inventory[k] = {"dependencies": {}}
            for name, raw in side.items():
                from hashlib import sha256

                oid = sha256(raw).hexdigest()
                if snapshot.allowed(name):
                    p = side_root / name
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(raw)
                    tree[k][name] = oid
                if name.endswith((".terraform.lock.hcl", "package-lock.json")):
                    inventory[k]["dependencies"][name] = oid
        for file, data in (("inventory.json", inventory), ("tree-id.json", tree)):
            (root / file).write_text(json.dumps(data))
        meta = {
            "changed": sorted(
                f
                for f in old.keys() | new.keys()
                if old.get(f) != new.get(f) and snapshot.allowed(f)
            )
        }
        return ci.analyze(root, meta)

    def test_new_loop_no_peers(self):
        after = {
            **BASE,
            "infra/other/.terraform.lock.hcl": b"opaque",
            WORKFLOW: flow(
                '|\n          for dest in infra/main infra/other; do\n            terraform -chdir="$dest" init\n          done'
            ),
        }
        res = self.compare(BASE, after)
        self.assertEqual(len(res["issues"]), 1)
        self.assertEqual(res["issues"][0]["line"], 7)
        self.assertEqual(res["issues"][0]["locks"], [TF_LOCK, "infra/other/.terraform.lock.hcl"])
        self.assertEqual(res["issues"][0]["version"], "1.10.4")
        self.assertEqual(len(list(ci.questions(res))), 1)
        self.assertFalse(res["warnings"])

    def test_regression_and_guards(self):
        guarded = {**BASE, WORKFLOW: flow(INIT + " -lockfile=readonly")}
        after = {**BASE, WORKFLOW: flow(INIT)}
        self.assertEqual(len(self.compare(guarded, after)["issues"]), 1)
        self.assertFalse(self.compare(after, guarded)["issues"])
        for safer in [INIT + "\n      - run: git diff --exit-code", "npm ci", "echo npm install"]:
            self.assertFalse(self.compare(BASE, {**BASE, WORKFLOW: flow(safer)})["issues"])
        self.assertTrue(self.compare(BASE, {**BASE, WORKFLOW: flow("npm install")})["issues"])

    def test_unchanged_policy_does_not_flood(self):
        old = {**BASE, WORKFLOW: flow("npm install")}
        self.assertFalse(
            self.compare(old, {**old, WORKFLOW: b"# comment\n" + old[WORKFLOW]})["issues"]
        )
        self.assertFalse(
            self.compare(old, {**old, "package.json": b'{"scripts":{"test":"example"}}'})["issues"]
        )
        new = {**old, "package.json": b'{"dependencies":{"extra":"1"}}'}
        issue = self.compare(old, new)["issues"][0]
        self.assertTrue(issue["existed"])
        new["package-lock.json"] = b"changed"
        self.assertFalse(self.compare(old, new)["issues"])
        with patch.object(ci, "parse", side_effect=AssertionError("should not start")):
            self.assertFalse(self.compare(old, {**old, "src/panel.ts": b"export {}"})["issues"])

    def test_missing_or_ambiguous_does_not_claim_success(self):
        for workflow in [
            b"!!bad yaml",
            flow("npm install --prefix $unknown"),
            flow("terraform init"),
        ]:
            res = self.compare(BASE, {**BASE, WORKFLOW: workflow})
            self.assertFalse(res["issues"])
            self.assertTrue(res["warnings"])

    def test_switches_between_versions(self):
        after = {
            **BASE,
            "infra/other/.terraform.lock.hcl": b"opaque",
            "infra/other/.terraform-version": b"1.9.2",
            WORKFLOW: flow(
                '|\n          for dest in infra/main infra/other; do\n            terraform -chdir="$dest" init\n          done'
            ),
        }
        res = self.compare(BASE, after)
        self.assertEqual({i["version"] for i in res["issues"]}, {"1.10.4", "1.9.2"})


class Review(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t.setUpModule()
        cls.addClassCleanup(t.tearDownModule)
        for name, raw in {**BASE, "infra/nonstandard/.terraform-version": b"custom-path"}.items():
            p = t.REPO / name
            p.parent.mkdir(exist_ok=True, parents=True)
            p.write_bytes(raw)
        t.git("add", "--", "infra", "package.json", "package-lock.json")
        t.git("commit", "-qm", "definitions")
        f = t.REPO / WORKFLOW
        f.parent.mkdir(parents=True)
        f.write_bytes(flow(INIT))
        t.git("add", "--", WORKFLOW)
        t.git("commit", "-qm", "validation")
        cls.frozen = t.RUNS / t.start_again()

    def setUp(self):
        self.key = self._testMethodName
        self.root = (t.RUNS / self.key).resolve()
        shutil.copytree(self.frozen, self.root)
        self.plan = load(self.root / "input/plan.json")
        self.payload = {
            "checked": ["P1"],
            "about": t.about(),
            "findings": [t.finding(refs=[LINE], place=WORKFLOW, touch=[LINE])],
            "checks": [
                dict(id=f"問い{i + 1}", result="未確認", note="要調査")
                for i in range(len(self.plan["questions"]))
            ],
        }
        self.spec = {"ci": "C1", "basis": LINE}
        t.send("submit", self.key, "--finish", stdin=self.payload)

    def test_inventory_to_evidence(self):
        self.assertIn("C1", t.send("context", self.key, "ci"))
        self.assertIn("C1", t.send("brief", self.key))
        self.assertIn("C1", t.send("context", self.key, "questions"))
        self.assertTrue((self.root / "input/repo/infra/.terraform-version").is_file())
        self.assertFalse((self.root / "input/repo/infra/nonstandard/.terraform-version").exists())
        self.assertFalse((self.root / "input/repo" / TF_LOCK).exists())
        self.assertNotIn("opaque", t.send("context", self.key, "inventory"))
        t.send("next", self.key, result=2)
        msg = t.send("probe", self.key, "chat-1", stdin=self.spec)
        entry = json.loads(t.send("evidence", self.key, "chat-1"))[-1]
        if entry["state"] == evidence.UNKNOWN:
            self.assertIn("未確認", msg)
            self.assertNotIn("V1", t.send("next", self.key))
        else:
            self.assertEqual(entry["state"], evidence.CONDITIONAL)
            self.assertIn("条件付き再現", t.send("next", self.key))
            self.assertEqual(entry["proof"]["repo"], entry["proof"]["replay"])

    def test_reference_binding(self):
        t.send("probe", self.key, "chat-1", stdin={"ci": "C2", "basis": LINE}, result=2)
        p = self.root / "input/ci.json"
        p.write_text("{}")
        t.send("probe", self.key, "chat-1", stdin=self.spec, result=2)

    def test_inconsistent_control_and_missing_reference(self):
        info = load(self.root / "source.json")
        with patch.object(
            ci_control,
            "check",
            side_effect=[dict(confirmed=True, version="1.10.4"), dict(confirmed=False)],
        ):
            result, _ = evidence.evaluate(
                self.root, info, dict(body=self.payload["findings"][0]), self.spec, {}
            )
            self.assertEqual(result, evidence.UNKNOWN)
        with self.assertRaises(Problem):
            evidence.evaluate(self.root, info, dict(body={"refs": ["desc.md:1"]}), self.spec, {})


if __name__ == "__main__":
    unittest.main()
