"""Test discovery only parses the pinned inputs. It never imports project code."""

import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import test_targets as targets
from prreview.core import Problem, atomic, digest


class TestTargets(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name).resolve()
        self.tree = {"repo": {}}
        self.item = {"kind": "指摘", "body": {"refs": ["repo/a/src/units.ts:1"]}}
        self.board = {"X": {"item": self.item}}
        self.add("a/src/units.ts", "export const amount = 1")

    def add(self, name, text):
        atomic(self.run/"input/repo"/name, text)
        raw = text.encode()
        self.tree["repo"][name] = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()

    def candidates(self):
        return targets.discover(self.run, {}, self.tree, self.item)

    def render(self):
        f = self.run/"input/tree-id.json"
        atomic(f, self.tree)
        atomic(self.run/"source.json", dict(artifacts={f.name: digest(f.read_bytes())}))
        return targets.render(self.run, self.board, "item")

    def test_direct_reexports_aliases_and_neighbors(self):
        self.add("a/package.json", "{}")
        self.add("b/package.json", "{}")
        self.add("a/tsconfig.json", '{"extends":"./tsconfig.base"}')
        self.add("a/tsconfig.base.json", '{"compilerOptions":{"paths":{"@/*":["./src/*"]}}}')
        self.add("a/src/main.ts", 'export * from "./units.js"; export * from "./main"')
        self.add("a/tests/direct.spec.ts", 'throw Error("must not run")\nimport { amount } from "@/units"')
        self.add("a/tests/wrapper.test.jsx", 'const read = () => import("../src/main")')
        self.add("a/tests/cjs.test.cjs", 'const value = require("../src/units")')
        self.add("a/src/__tests__/units.test.ts", 'throw Error("never execute")')
        self.add("a/src/neighbour.spec.tsx", 'const v = <div />')
        self.add("b/src/__tests__/units.test.ts", 'import { amount } from "@/units"')
        data = self.candidates()
        self.assertEqual(data["targets"], ["a/src/units.ts"])
        self.assertEqual([t["path"] for t in data["tests"]], [
            "a/tests/cjs.test.cjs", "a/tests/direct.spec.ts", "a/tests/wrapper.test.jsx",
            "a/src/__tests__/units.test.ts", "a/src/neighbour.spec.tsx"])
        text = self.render()
        for part in ("2行から直接参照", "間接参照（2段）", "未実行", "書き方の参考"):
            self.assertIn(part, text)
        self.assertFalse((self.run/"verification.jsonl").exists())

    def test_no_match_for_strings_types_or_long_chain(self):
        self.add("a/tests/type.spec.ts", 'import type { Amount } from "../src/units"')
        self.add("a/tests/type-only.spec.ts", 'import { type Amount } from "../src/units"')
        self.add("a/tests/text.spec.ts", '// import "../src/units"\nconst t = \'require("../src/units")\'')
        self.add("a/tests/long.spec.ts", 'import "./first"')
        for a, b in [("first", "second"), ("second", "third"), ("third", "../src/units")]:
            self.add("a/tests/" + a + ".ts", f'import "./{b}"')
        self.assertEqual(self.candidates()["tests"], [])
        self.assertIn("存在しないとは限りません", self.render())

    def test_cited_test_first_and_invalid_key(self):
        self.add("a/src/invoice.spec.js", 'require("./units")')
        self.add("a/tests/main.test.js", "const placeholder = 0")
        self.item["body"]["refs"].append("a/tests/main.test.js:1")
        rows = self.candidates()["tests"]
        self.assertEqual(rows[0]["path"], "a/tests/main.test.js")
        self.assertIn("指摘の根拠", rows[0]["reason"])
        with self.assertRaises(Problem):
            targets.render(self.run, self.board, "other")

    def test_tampering_and_links_rejected(self):
        name = "a/tests/extra.spec.ts"
        self.add(name, 'import "../src/units"')
        p = self.run/"input/repo"/name
        p.write_text("edited")
        with self.assertRaises(Problem):
            self.candidates()
        p.unlink()
        p.symlink_to("../src/units.ts")
        with self.assertRaises(Problem):
            self.candidates()

    def test_reports_limits_and_parser_failure(self):
        for i in range(4):
            self.add(f"a/src/other{i}.spec.ts", 'const x = import(path)')
        with patch.object(targets, "MAX_RESULTS", 1), patch.object(targets, "MAX_FILES", 3):
            text = self.render()
            for part in ("解析上限", "上位1件", "計算で決まる"):
                self.assertIn(part, text)
        with patch.object(targets, "run_child", side_effect=Problem("invalid")):
            self.assertIn("解析は未完了", self.render())

    def test_forbidden_or_noncode_refs(self):
        self.item["body"]["refs"] = ["before/a/src/units.ts:1"]
        with self.assertRaises(Problem):
            self.candidates()
        self.add("guide.md", "intro")
        self.item["body"]["refs"] = ["guide.md:1"]
        self.assertIn("追跡できる", self.render())


if __name__ == "__main__":
    main()
