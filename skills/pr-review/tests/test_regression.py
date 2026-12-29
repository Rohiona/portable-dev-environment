"""Offline fixtures for the boundary between an assertion and a review finding."""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import evidence as ev, jest_runner, regression, core, improvements


def result(name, fail=False, actual=1):
    matcher = {"expected": 0, "actual": actual, "name": "toBe", "pass": False}
    details = [dict(matcherResult=matcher)] if fail else []
    case = {
        "invocations": 1, "numPassingAsserts": int(not fail),
        "failureDetails": details, "status": "failed" if fail else "passed",
    }
    case["fullName"] = name
    return case


def batch(fail=True, focus=False, actual=1):
    rows = [result("empty", fail, actual)]
    if not focus:
        rows.append(result("normal"))
    return rows, int(fail), dict(s={"0": 1}, statementMap={"0": dict(start=dict(line=2))})


class Verification(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name).resolve()
        self.item = dict(id="chat-1", kind="指摘", sha="v", body=dict(
            title="件数", kind="指摘", refs=["repo/src/count.ts:2"]))
        self.board = {"X": {"chat-1": self.item}, "answered": []}
        self.plan = dict(test="src/count.test.ts", target="src/count.ts",
                         name="empty", control="normal", expected=0, received=1)
        self.spec = dict(condition="空の一覧", basis="desc.md:1", jest=self.plan)
        self.tree = {"repo": {}, "before": {}}
        self.write("src/count.ts", "// approved\nexport const count = a => a.length || 1")
        self.write("src/count.test.ts", "// original")
        self.info = dict(head="a"*40, base="b"*40, verification=1,
                         description_sha256=core.digest(b"size"))
        (self.run/"input/desc.md").write_bytes(b"size")
        self.sync()
        core.atomic(self.run/"done.json", {})
        m = patch.object(jest_runner, "environment", return_value=(None, None, {"node": "22"}))
        self.environment = m.start()
        self.addCleanup(m.stop)
        m = patch.object(jest_runner, "execute")
        self.execute = m.start()
        self.addCleanup(m.stop)

    def write(self, name, body, side="repo"):
        path = self.run/"input"/side/name
        path.parent.mkdir(parents=True, exist_ok=True)
        b = body.encode()
        path.write_bytes(b)
        self.tree[side][name] = hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()

    def sync(self):
        path = self.run/"input/tree-id.json"
        core.atomic(path, self.tree)
        self.info["artifacts"] = {"tree-id.json": core.digest(path.read_bytes())}
        core.atomic(self.run/"source.json", self.info)

    def verify(self, *batches, repo=".", replay=False):
        self.execute.side_effect = batches
        ev.record(self.run, self.board, "chat-1", self.spec, replay=replay, jest_repo=repo)
        return ev.history(self.run, self.board)["chat-1"]

    def test_existing_case_and_fresh_authorization_for_replay(self):
        r = self.verify(batch(), batch(focus=True))
        case = r["proof"]["jest"]
        self.assertEqual((r["state"], case["added"], case["lines"]), (ev.CONDITIONAL, False, [2]))
        self.assertIn("既存テスト", ev.show(r))
        self.assertEqual(self.verify(repo=None, replay=True)["state"], ev.UNKNOWN)
        self.assertEqual(self.environment.call_count, 1)
        self.assertEqual(self.execute.call_count, 2)

    def test_append_only_green_baseline_and_unchanged_inputs(self):
        self.plan["code"] = 'test("empty", () => expect(count([])).toBe(0))'
        r = self.verify(([result("normal")], 0, {}), batch(), batch(focus=True))
        self.assertTrue(r["proof"]["jest"]["added"])
        self.assertEqual(r["proof"]["jest"]["baseline"], 1)
        self.assertEqual(self.execute.call_args_list[0].args[1][self.plan["test"]], "// original")
        self.assertIn(self.plan["code"], self.execute.call_args.args[1][self.plan["test"]])
        self.assertEqual((self.run/"input/repo/src/count.test.ts").read_text(), "// original")
        for baseline in [batch(), batch(False), ([result("lost")], 0, {})]:
            self.assertEqual(self.verify(baseline, batch(), batch(focus=True))["state"], ev.UNKNOWN)

    def test_missing_basis_and_unavailable_environment_remain_visible(self):
        self.spec["basis"] = None
        self.plan.update(test="new.spec.ts", code="test()")
        r = self.verify(batch(), batch(focus=True))
        self.assertEqual(r["state"], ev.UNKNOWN)
        self.assertIn("RED", ev.show(r))
        self.assertIn("仕様", r["improvement"]["setup"])
        self.environment.side_effect = core.Problem("未導入")
        r = self.verify()
        self.assertIn("未導入", r["reason"])
        self.assertEqual(r["state"], ev.UNKNOWN)
        self.assertEqual(len(improvements.tasks(self.run, self.board, {"chat-1": r})), 1)

    def test_no_silent_promotion_on_wrong_reason_or_failed_control(self):
        for row in [result("normal", True), dict(result("normal"), numPassingAsserts=0),
                    result("duplicate"), dict(result("normal"), status="pending")]:
            self.assertEqual(self.verify(([result("empty", True),row],1,{}))["state"], ev.UNKNOWN)
        exception = batch()
        exception[0][0]["failureDetails"] = [{}]
        for trial in [batch(actual=True), batch(False), exception]:
            self.assertEqual(self.verify(trial, batch(False, True))["state"], ev.UNKNOWN)
        self.assertEqual(self.verify(batch(),batch(False,True))["state"], ev.UNKNOWN)
        self.assertEqual(self.verify(batch(),(batch(focus=True)[0],1,{}))["state"], ev.UNKNOWN)
        self.assertEqual(self.verify(batch(actual=2))["state"], ev.UNKNOWN)

    def test_missing_and_wrong_attestation(self):
        for keyword, value in [("target", "src/other.ts"), ("test", "../x.test.ts"),
                               ("test","src/count.ts"), ("control","empty"),
                               ("files",[".env"]), ("files",["package.json"]),
                               ("modules",["/tmp/pkg"]), ("aliases",{"x":"../file.ts"}),
                               ("command","test")]:
            with self.subTest(keyword=keyword), self.assertRaises(core.Problem):
                ev.evaluate(self.run, self.info, self.item,
                            dict(self.spec, jest={**self.plan,keyword:value}), {}, jest_repo=".")
        (self.run/"input/repo/src/count.ts").write_text("stale")
        with self.assertRaises(core.Problem):
            self.verify()
        self.execute.assert_not_called()

    def test_compare_frozen_case_on_both_sides(self):
        self.write("src/count.ts", "// prior\nexport const count = a => a.length", "before")
        self.sync()
        r = self.verify(batch(),batch(focus=True),batch(False),batch(False,True))
        self.assertEqual(r["proof"]["comparison"],"今回から")
        self.item["body"]["before_answer"]="いいえ"
        r = self.verify(batch(),batch(focus=True),batch(),batch(focus=True))
        self.assertEqual(r["state"],ev.UNKNOWN)
        self.assertEqual(r["proof"]["comparison"],"以前から")


class LocalRunner(TestCase):
    def test_inputs_only_and_fixed_arguments(self):
        folders = []
        def child(args, root, env, seconds, *, resolve=False):
            self.assertNotIn("NODE_OPTIONS", env)
            self.assertNotIn("GITHUB_TOKEN", env)
            self.assertIn("--permission", args)
            self.assertIn("--no-addons", args)
            self.assertEqual([s for s in args if s.startswith("--allow-fs-write")],
                             ["--allow-fs-write=" + str(root.parent / "tmp")])
            if resolve:
                return 0, b"[]"
            folders.append(root)
            self.assertEqual((root / "src/a.ts").read_text(), "module")
            self.assertEqual((root / "src/a.test.ts").read_text(), "test")
            self.assertNotIn("scripts", core.load(root/"package.json"))
            self.assertIn("--no-cache", args)
            self.assertIn("--runInBand", args)
            self.assertIn("--coverage", args)
            self.assertEqual(args[-1], str(root / "src/a.test.ts"))
            self.assertEqual(args[-2], "--runTestsByPath")
            out = Path(args[args.index("--outputFile")+1])
            suite = dict(name=args[-1], assertionResults=[result("empty",True)])
            payload = dict(success=False, numRuntimeErrorTestSuites=0,
                           coverageMap={str(root/"src/a.ts"): {"lines": [1]}}, testResults=[suite])
            out.write_text(json.dumps(payload))
            return 1, None

        files = {"src/a.ts":"module", "src/a.test.ts":"test"}
        plan = dict(name="empty",target="src/a.ts",test="src/a.test.ts")
        with TemporaryDirectory() as tmp, patch.object(jest_runner,"_process",child):
            for _ in range(2):
                rows, code, hit = jest_runner.execute((Path("node"),Path(tmp),{}),files,plan,focus=True)
                self.assertEqual((code,rows[0]["fullName"],hit["lines"]),(1,"empty",[1]))
        self.assertNotEqual(*folders)
        self.assertFalse(any(p.exists() for p in folders))

    def test_reject_unpinned_setup_before_launch(self):
        with TemporaryDirectory() as tmp, patch.object(jest_runner,"run_child") as launch:
            repo = Path(tmp).resolve()
            deps = repo / "node_modules/jest"
            deps.mkdir(parents=True)
            core.atomic(deps/"package.json",dict(name="jest",version="29.0.0"))
            with patch.object(jest_runner.library_files,"_locked",return_value=(
                    "package-lock.json","29.7.0",[Path("node_modules/jest")])):
                with self.assertRaisesRegex(core.Problem,"ロック"):
                    jest_runner.environment(str(repo),"f"*40,"app.ts",[])
            launch.assert_not_called()


if __name__ == "__main__":
    main(verbosity=2)
