"""Verification follows the tested revision's call path, including unchanged helpers."""

import unittest

import test_cli as cli
from prreview.core import Problem, load
from prreview.mock_graph import slice_for


@unittest.skipUnless((cli.ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "install pinned graph runtime")
class MockGraph(unittest.TestCase):
    def test_referenced_body_and_only_its_dependencies(self):
        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        src = cli.REPO / "src"
        for name in ("a", "b"):
            (src / f"{name}.ts").write_text(
                'import {length} from "./length"\n'
                'export function run(s:string){\n  return length(s)\n}\n'
                'export function unrelated(){return false}\n')
        (src / "length.ts").write_text(
            'export function length(s:string) {return s.length}\n'
            'export function spare(){return 0}\n')
        entry = src / "entry.ts"
        for called in ("old", "next"):
            entry.write_text(
                'import {run as old} from "./a"\n'
                'import {run as next} from "./b"\n'
                'export function target(s:string){\n'
                f'  return {called}(s)\n'
                '}\n'
                'export function untouched(s:string){return old(s)}\n'
                'export const flag = true\n')
            cli.git("add", "--", "src/a.ts", "src/b.ts", "src/entry.ts", "src/length.ts")
            cli.git("commit", "-qm", called)
        key = cli.send("start", "--graph", "--brief", "--repo", cli.REPO, "--base", "HEAD~").split()[0]
        run = cli.RUNS / key
        info = load(run / "source.json")
        files = ["src/a.ts", "src/b.ts", "src/length.ts"]

        def resolve(helpers, line=4):
            return slice_for(run, info, "src/entry.ts", [(line, line)], helpers)

        scope = resolve(files)
        self.assertEqual(scope["ranges"], {"src/entry.ts": [[3, 5]], "src/b.ts": [[2, 4]],
                                           "src/length.ts": [[1, 1]]})
        self.assertEqual({(l["from"], l["line"], l["to"]) for l in scope["links"] if l["rel"] == "CALLS"},
                         {("src/entry.ts", 4, "src/b.ts"), ("src/b.ts", 3, "src/length.ts")})
        self.assertEqual(resolve(files, 7)["ranges"], {"src/entry.ts": [[7, 7]]})
        hidden = resolve([])
        self.assertEqual(hidden["ranges"], {"src/entry.ts": [[3, 5]]})
        self.assertIn("src/b.ts", {l["to"] for l in hidden["links"]})
        with self.assertRaises(Problem):
            resolve(files, 99)
        with (run / "input/review.lbdb").open("ab") as db:
            db.write(b"changed")
        with self.assertRaisesRegex(Problem, "保存時"):
            resolve(files)

    def test_older_session(self):
        self.assertIsNone(slice_for(None, {}, "src/entry.ts", [(1, 1)], []))


if __name__ == "__main__":
    unittest.main()
