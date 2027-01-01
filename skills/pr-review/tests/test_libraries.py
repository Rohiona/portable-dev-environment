"""Opt-in CLI contract. All sources, locks and declarations are local fixtures."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_library_files as fixtures
from prreview.core import atomic, digest

ROOT = Path(__file__).resolve().parents[1] / "scripts"


class Comparison(unittest.TestCase):
    def setUp(self):
        f = fixtures.LibraryFiles()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f = f
        self.run = f.repo / "private" / "case"
        (self.run / "review").mkdir(parents=True)
        f.write(fixtures.PACKAGE + "/index.js", "throw Error('Do not load JS')")
        f.write(fixtures.PACKAGE + "/index.d.ts", """
export declare enum Flags {
  BASE,
  /** Label 19 uses an alternative representation. */
  ALTERNATIVE
}
export declare enum Kind { LABEL_19 }
export interface Options {
  /** @default true */
  padded?: boolean
}
export interface Result {
  /** Depends on {@link Options.padded}. */
  token: string
}
export declare function print(id: string, opt?: Options): Result
""")
        tree, pins = {}, {}
        for side, content in [
            ("before", 'import {Flags,Kind} from "@fixture/box";const c=[Flags.BASE,Kind.LABEL_19]'),
            ("repo", 'import * as printer from "@fixture/box"; const k={t:"Label19"};'
                     'export const formatted=printer.print(k.t).token;'),
        ]:
            f.write(fixtures.SOURCE, content)
            f.commit()
            pins[side] = f.sha
            tree[side] = {fixtures.SOURCE: f.git("rev-parse", f.sha + ":" + fixtures.SOURCE)}
            atomic(self.run / "input" / side / fixtures.SOURCE, content)
        artifacts = {}
        for key, data in (("tree-id.json", tree), ("plan.json", dict(files=[{"file": fixtures.SOURCE}]))):
            target = self.run / "input" / key
            atomic(target, data)
            artifacts[key] = digest(target.read_bytes())
        atomic(self.run / "source.json", dict(base=pins["before"], head=pins["repo"], artifacts=artifacts))

    def invoke(self, *args, rc=0):
        result = subprocess.run(
            [str(ROOT/"pr-review"), "libraries", "case", "--repo", str(self.f.repo), *args],
            capture_output=True, text=True, timeout=40,
            env=dict(os.environ, PR_REVIEW_RUNS=str(self.run.parent)),
        )
        self.assertEqual(result.returncode, rc, result.stderr)
        return result.stdout

    def test_output_and_no_decision(self):
        text = self.invoke()
        self.assertIn("Flags.ALTERNATIVE", text)
        self.assertIn("padded", text)
        self.assertIn("true", text)
        data = json.loads(self.invoke("--json"))
        self.assertEqual(data["counts"], dict(imports=2, resolved=2, links=1, notes=1, incomplete=0))
        self.assertFalse((self.run / "done.json").exists())
        self.assertFalse((self.run / "verification.jsonl").exists())
        self.assertFalse((self.run / "review/decisions.jsonl").exists())

    def test_different_installation_remains_visible(self):
        self.f.install(version="9.9.9")
        data = json.loads(self.invoke("--json"))
        self.assertEqual(data["counts"]["incomplete"], 2)
        self.assertTrue(all(r["gaps"] and not r["links"] for r in data["uses"]))
        self.assertNotIn(str(self.f.repo), json.dumps(data))

    def test_changed_input_is_rejected(self):
        atomic(self.run / "input/repo" / fixtures.SOURCE, "unrelated")
        self.invoke("--json", rc=2)


if __name__ == "__main__":
    unittest.main()
