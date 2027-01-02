"""Round-trip synthetic snapshots with the optional graph runtime."""

from collections import Counter
import csv
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DEPS = ROOT / ".deps"
PINNED = DEPS / "graph-python"
sys.path[:0] = [str(ROOT / "scripts"), str(PINNED)]

from prreview.core import Problem, node_env
from prreview.graph_store import SIDES, connection, execute
from prreview.whole_store import insert, summary

PATH = 'src/引用「a,b」"x".ts'
NAME = '  "日本語", \\n\\'
HEADER = "id,rev,file,kind,name,lo,hi,start,stop,changed"


@unittest.skipUnless((PINNED / "ladybug/__init__.py").is_file(), "install the pinned graph runtime")
class Store(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="graph '試験' ")))
        self.stage = root / "csv '入力' "
        self.stage.mkdir()
        self.db = root / "test.lbdb"
        self.spec = dict(base="base-id", head="head-id", patch="diff-id", files=[
            dict(path=PATH, before=[1, 2, 4], repo=[3, 4]),
            dict(path="new.ts", before=[], repo=[1]),
        ])
        self.nodes = {
            "before": [(1, "before", PATH, "File", "a", 0, 0, 0, 0, "true"),
                       (2, "before", PATH, "SourceFile", "", 1, 8, 0, 88, "true")],
            "repo": [(10, "repo", PATH, "File", "b", 0, 0, 0, 0, "true"),
                     (11, "repo", PATH, "SourceFile", "", 1, 7, 0, 75, "true"),
                     (12, "repo", PATH, "Identifier", NAME, 5, 5, 44, 66, "false"),
                     (13, "repo", "new.ts", "File", "NULL", 0, 0, 0, 0, "true")],
        }
        self.edges = {"before": [(1, 2, "TREE")],
                      "repo": [(10, 11, "TREE"), (11, 12, "CHILD"), (11, 12, "CHILD")]}

    def write(self):
        for side in SIDES:
            nodes, edges = self.nodes[side], self.edges[side]
            files = {row[2]: row[0] for row in nodes if row[3] == "File"}
            stats = dict(side=side, files=len(files), ast=len(nodes) - len(files),
                         kinds=Counter(row[3] for row in nodes), counts=Counter(row[2] for row in edges),
                         changedNodes=sum(row[-1] == "true" for row in nodes),
                         directLines=sum(len(item[side]) for item in self.spec["files"]))
            for key, data in (("files", files), ("stats", stats)):
                (self.stage / f"{side}-{key}.json").write_text(json.dumps(data), encoding="utf8")
            for table, header, rows in (("nodes", HEADER, nodes), ("edges", "src,dst,rel", edges)):
                with (self.stage / f"{side}-{table}.csv").open("w", encoding="utf8", newline="") as out:
                    out.write(header + "\n")
                    csv.writer(out, lineterminator="\n").writerows(rows)

    def build(self):
        cwd = Path.cwd()
        try:
            with connection(self.db, read_only=False) as conn:
                result = insert(conn, self.stage, self.spec)
                execute(conn, "CHECKPOINT")
                return result
        finally:
            self.assertEqual(Path.cwd(), cwd)

    def test_reopen_preserves_rows_links_and_changes(self):
        self.write()
        result = self.build()
        self.assertEqual(result, dict(nodes=12, edges=13, changedNodes=9, files=dict(before=1, repo=2),
                                      changedLines=dict(before=3, repo=3)))
        with connection(self.db) as conn:
            self.assertEqual(summary(conn), result)
            rows = execute(conn, "MATCH (v:Ast) RETURN v.id,v.rev,v.file,v.kind,v.name,"
                                 "v.lo,v.hi,v.start,v.stop,v.changed ORDER BY v.id")
            self.assertEqual(rows[:6], [[*n[:-1], n[-1] == "true"] for s in SIDES for n in self.nodes[s]])
            self.assertEqual([r[1:5] for r in rows[6:8]], [
                ["before", "", "Revision", "base-id"], ["repo", "", "Revision", "head-id"]])
            self.assertEqual([r[1:7] for r in rows[8:]], [
                ["before", PATH, "Delta", "diff-id", 1, 2], ["before", PATH, "Delta", "diff-id", 4, 4],
                ["repo", PATH, "Delta", "diff-id", 3, 4], ["repo", "new.ts", "Delta", "diff-id", 1, 1]])
            before, repo, old1, old2, new, added = [row[0] for row in rows[6:]]
            self.assertCountEqual(execute(conn, "MATCH (a:Ast)-[e:Arc]->(b:Ast) RETURN a.id,b.id,e.rel"),
                                  [[*edge] for s in SIDES for edge in self.edges[s]] + [
                                      [before, 1, "HAS_FILE"], [repo, 10, "HAS_FILE"], [repo, 13, "HAS_FILE"],
                                      [before, repo, "NEXT"], [1, 10, "SAME_PATH"],
                                      [1, old1, "CHANGED_RANGE"], [1, old2, "CHANGED_RANGE"],
                                      [10, new, "CHANGED_RANGE"], [13, added, "CHANGED_RANGE"]])

    def test_no_tree_has_empty_tables(self):
        self.stage = None
        result = self.build()
        self.assertEqual(result, dict(nodes=0, edges=0, changedNodes=0, files=dict(before=0, repo=0),
                                      changedLines=dict(before=0, repo=0)))
        with connection(self.db) as conn:
            self.assertEqual(summary(conn), result)

    def test_empty_side_can_have_header_only_csv(self):
        self.nodes["before"] = self.edges["before"] = []
        self.spec["files"][0]["before"] = []
        self.write()
        self.assertEqual(self.build()["files"], dict(before=0, repo=2))

    def test_rejects_swapped_header(self):
        self.write()
        (self.stage / "repo-edges.csv").write_text("dst,src,rel\n")
        with self.assertRaisesRegex(Problem, "CSV"):
            self.build()

    def test_rejects_different_relationships_at_equal_count(self):
        self.write()
        (self.stage / "before-edges.csv").write_text("src,dst,rel\n1,2,CHILD\n")
        with self.assertRaisesRegex(Problem, "保存前"):
            self.build()

    def test_rejects_swapped_file_ids_at_equal_count(self):
        self.write()
        (self.stage / "repo-files.json").write_text(json.dumps({PATH: 13, "new.ts": 10}))
        with self.assertRaisesRegex(Problem, "ファイルとノード"):
            self.build()

    def test_rejects_duplicate_changed_line(self):
        self.spec["files"][0]["repo"] = [3, 4, 4]
        self.write()
        with self.assertRaisesRegex(Problem, "変更行"):
            self.build()

    def test_rejects_truncated_csv(self):
        self.write()
        (self.stage / "repo-edges.csv").write_text("src,dst,rel\n")
        with self.assertRaisesRegex(Problem, "保存前"):
            self.build()

    def test_rejects_null_position(self):
        self.nodes["repo"][2] = (12, "repo", PATH, "Identifier", NAME, "", 5, 44, 66, "false")
        self.write()
        with self.assertRaises((Problem, RuntimeError)):
            self.build()

    def test_rejects_dangling_edge(self):
        self.edges["repo"].append((11, 999, "CHILD"))
        self.write()
        with self.assertRaises((Problem, RuntimeError)):
            self.build()


if __name__ == "__main__":
    # Match graph._invoke, including the separate interpreter and macOS loader.
    if not sys.flags.isolated and (PINNED / "ladybug/__init__.py").is_file():
        runtime = os.environ.get("PR_REVIEW_GRAPH_PYTHON", sys.executable)
        env = node_env()
        if sys.platform == "darwin" and (DEPS / "openssl3/libssl.3.dylib").is_file():
            env["DYLD_LIBRARY_PATH"] = str(DEPS / "openssl3")
        os.execve(runtime, [runtime, "-IBS", __file__, *sys.argv[1:]], env)
    unittest.main()
