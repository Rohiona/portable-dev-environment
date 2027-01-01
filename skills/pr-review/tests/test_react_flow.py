"""Exercise lock selection through the public CLI with a disposable Git history."""

import json
import shutil
import subprocess
import unittest

import test_cli as cli
from test_screen import CODE, plan


MATCH = {"react": "18.3.1", "react-dom": "18.3.1"}
OTHER = {"react": "19.0.0", "react-dom": "19.0.0"}


def write(path, value):
    target = cli.REPO / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(value if isinstance(value, str) else json.dumps(value))


def lock(folder, versions, *, workspace=False, schema=3):
    packages = {"": {"dependencies": versions}}
    for name, version in versions.items():
        packages["node_modules/" + name] = {"version": version}
    if workspace:
        packages[""]["workspaces"] = ["apps/*"]
        for name, deps in (("plain", MATCH), ("local", OTHER)):
            member = f"apps/{name}"
            packages[member] = {"name": name, "dependencies": deps}
            packages["node_modules/" + name] = {"link": True, "resolved": member}
            write(member + "/package.json", packages[member])
        for name, version in OTHER.items():
            packages["apps/local/node_modules/" + name] = {"version": version}
    write(folder + "package.json", packages[""])
    write(folder + "package-lock.json", {"lockfileVersion": schema, "packages": packages})


class ReactFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cli.setUpModule()
        cls.addClassCleanup(cli.tearDownModule)
        lock("", MATCH, workspace=True)
        lock("legacy/", OTHER)
        lock("legacy/nested/", MATCH, schema=2)
        lock("missing/", {"react": MATCH["react"]})
        lock("mixed/", {**MATCH, "react-dom": OTHER["react-dom"]})
        lock("upgrade/", {"react-dom": MATCH["react-dom"]})
        lock("switch/", {name: "18.2.0" for name in MATCH})
        write("apps/plain/other.tsx", 'export {default} from "../local/card"')
        for before in (True, False):
            if not before:
                lock("upgrade/", MATCH)
                lock("switch/", MATCH)
            for folder in ("apps/plain", "apps/local", "legacy", "legacy/nested",
                           "missing", "mixed", "upgrade", "switch"):
                write(folder + "/label.ts", "export const format = s => s")
                write(folder + "/card.tsx", CODE.replace('silent?"":"error"', '"error"') if before else CODE)
            cli.git("add", "--", "apps", "legacy", "missing", "mixed", "upgrade", "switch",
                    "package.json", "package-lock.json")
            cli.git("commit", "-qm", "before" if before else "after")
        cls.frozen = cli.RUNS / cli.send(
            "start", "--repo", cli.REPO, "--base", "HEAD~", "--new",
            "--description", "通信失敗を表示する。"
        ).split()[0]
        # Live files now say the opposite. Only the two recorded trees may be consulted.
        lock("legacy/", MATCH)
        lock("upgrade/", OTHER)

    def setUp(self):
        self.key = self._testMethodName
        self.root = cli.RUNS / self.key
        shutil.copytree(self.frozen, self.root)

    def preview(self, folder):
        args = dict(ui={"entry": folder + "/card.tsx"}, scenario=plan()["control"]["scenario"])
        return json.loads(cli.send("ui-preview", self.key, stdin=args))

    def probe(self, folder):
        entry = folder + "/card.tsx"
        line = f"repo/{entry}:6"
        data = json.loads((self.root / "input/plan.json").read_text())
        cli.send("submit", self.key, "--finish", stdin=dict(
            about=cli.about(), checked=[p["id"] for p in data["packets"]],
            checks=[dict(id=f"問い{i+1}", result="未確認", note="確認待ち。")
                    for i in range(len(data["questions"]))],
            findings=[cli.finding(place=entry, refs=[line], touch=[line],
                                  before_refs=[f"before/{entry}:6"])]))
        cli.send("probe", self.key, "chat-1", stdin=dict(plan(), ui={"entry": entry}))
        return json.loads(cli.send("evidence", self.key, "chat-1"))[-1]

    def test_workspace_hoist_and_nearest_npm_lock(self):
        for folder in ("apps/plain", "legacy/nested"):
            with self.subTest(folder=folder):
                result = self.preview(folder)
                self.assertEqual(result["text"], "loaderror")
                self.assertEqual(result["versions"], MATCH)

    def test_local_versions_or_incomplete_lock_never_fall_back_to_root(self):
        for folder in ("apps/local", "legacy", "missing", "mixed"):
            with self.subTest(folder=folder):
                result = self.preview(folder)
                self.assertEqual(result["state"], "未確認")
                self.assertTrue(result["reason"])
                self.assertNotIn("text", result)

    def test_transitive_component_cannot_borrow_entry_version(self):
        args = dict(ui={"entry": "apps/plain/other.tsx"}, scenario=plan()["control"]["scenario"])
        result = json.loads(cli.send("ui-preview", self.key, "--full", stdin=args))
        self.assertEqual(result["state"], "未確認")
        self.assertIn("React", result["reason"])
        self.assertNotIn("frames", result)

    def test_unknown_does_not_become_a_question(self):
        record = self.probe("mixed")
        self.assertEqual(record["state"], "未確認")
        view = cli.send("next", self.key)
        for text in ("今提示できる指摘はありません", "改善課題", "未確認", "chat-1", record["reason"]):
            self.assertIn(text, view)
        self.assertNotIn("【V1・", view)
        self.assertIn(record["reason"], cli.send("next", self.key, "chat-1", result=2))
        usage = json.loads(cli.send("usage", self.key))
        self.assertEqual(usage["verification"]["unconfirmed"],
                         [{"item": "chat-1", "reason": record["reason"]}])
        self.assertEqual(usage["verification"]["unfinished"], ["chat-1"])
        cli.send("defer", self.key, "chat-1", "--reason", "版の組み合わせは別に確かめる")
        self.assertIn("今提示できる指摘はありません", cli.send("next", self.key))

    def test_runtime_follows_each_revision_without_substitution(self):
        available = subprocess.run(["node", cli.ROOT/"engine/ui-runtime.cjs"],
                                   capture_output=True, timeout=10).returncode == 0
        record = self.probe("switch")
        proof = record["proof"]
        self.assertEqual(proof["repo"]["react"]["actual"], MATCH)
        if available:
            self.assertEqual(proof["before"]["react"]["actual"],
                             {name: "18.2.0" for name in MATCH})
            self.assertEqual(proof["comparison"], "今回から")
        else:
            self.assertEqual(proof["comparison"], "比較不可")
            self.assertIn("18.2.0", proof["before"]["reason"])

    def test_tampered_frozen_resolutions_are_rejected(self):
        path = self.root/"input/inventory.json"
        path.write_text(path.read_text().replace("19.0.0", "18.3.1"))
        args = dict(ui={"entry":"legacy/card.tsx"}, scenario=plan()["control"]["scenario"])
        self.assertIn("収集時", cli.send("ui-preview",self.key,stdin=args,result=2))

    def test_old_side_missing_react_does_not_borrow_new_version(self):
        record = self.probe("upgrade")
        self.assertEqual(record["state"], "条件付き再現")
        self.assertEqual(record["proof"]["comparison"], "比較不可")
        self.assertTrue(record["proof"]["before"]["reason"])
        source = record["proof"]["repo"]["react"]
        self.assertEqual(source["lock"], "upgrade/package-lock.json")
        self.assertEqual(source["blob"], cli.git("rev-parse", "HEAD:upgrade/package-lock.json"))
        self.assertEqual(source["versions"], MATCH)
        self.assertEqual(source["actual"], MATCH)
        view = cli.send("next", self.key)
        self.assertIn("変更（資料上の見立て）", view)
        self.assertIn("変更前の制約", view)


if __name__ == "__main__":
    unittest.main()
