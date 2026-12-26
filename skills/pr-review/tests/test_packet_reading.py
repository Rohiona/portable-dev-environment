"""No original evidence is traded for related code. Scope and paging are explicit."""

from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli
from prreview import bundle, related
from prreview.core import load
from test_bundle import body


def rendered(run_id, args, budget=1000):
    blocks = []
    for page in range(1, 101):
        output = cli.send(args[0], run_id, *args[1:], "--budget", budget, "--page", page)
        part, n = body(output, page)
        blocks.append(part)
        if page == n:
            return "".join(blocks)
        expected = " ".join(["pr-review", args[0], run_id, *args[1:]])
        assert expected in output.splitlines()[0]
    raise AssertionError("too many pages")


class PacketReading(unittest.TestCase):
    def test_keep_line_numbers_and_source_bytes(self):
        prefix = "===== x.ts\n@@ -4,3 +4,3 @@\n"
        raw = prefix + "-    4     text  \n+    4 \t x\n     5   \n+  120  +    4   text\n"
        result = bundle.compact_packet(raw)
        self.assertEqual(result, prefix + "-4     text  \n+4 \t x\n 5   \n+120  +    4   text\n")
        self.assertEqual(
            re.sub(r"(?m)^([ +-])(\d+) ", lambda m: m[1] + m[2].rjust(5) + " ", result), raw
        )
        # This chunk begins in the middle of one extremely long source line.
        continuation = "===== long.ts\n+    9 data\n    12     code"
        self.assertEqual(bundle.compact_packet(continuation), continuation)

    def test_only_consecutive_matching_headings_are_shared(self):
        docs = [
            dict(n=i + 1, src=src, text=line)
            for i, (src, line) in enumerate(
                [
                    ("説明文", "［表示］件数は0件です。"),
                    ("説明文", "［表示］0も表示します。"),
                    ("docs/a.md", "［表示］こちらは別です。"),
                    ("説明文", "［表示］元に戻りました。"),
                    ("説明文", "［更新］処理を始めます。"),
                ]
            )
        ]
        self.assertEqual(
            bundle.compact_claims(docs),
            "■ 説明文　［表示］\n1. 件数は0件です。\n2. 0も表示します。\n"
            "3. docs/a.md　［表示］こちらは別です。\n4. 説明文　［表示］元に戻りました。\n"
            "5. 説明文　［更新］処理を始めます。",
        )

    def test_start_focus_and_page_union(self):
        with tempfile.TemporaryDirectory(prefix="part-setup-") as tmp:
            cli.REPO = Path(tmp) / "repo"
            cli.RUNS = Path(tmp) / "runs"
            repo = cli.REPO
            repo.mkdir()
            cli.git("init", "-q")
            cli.git("config", "user.name", "Local fixture")
            cli.git("config", "user.email", "test@example.invalid")
            (repo / "src").mkdir()
            (repo / "docs").mkdir()
            (repo / "docs/README.md").write_text("手順を確認してから変更する。\n" * 90)
            (repo / "src/lib.ts").write_text(
                "export function subtotal(n:number) {\n return n * 2\n}\n"
                + "export function slow() {\n"
                + "  // long definition\n" * 80
                + "  return 42\n}\n"
            )
            (repo / "src/main.ts").write_text("export const price = 1\n")
            (repo / "src/site.ts").write_text(
                "import {price} from './main'\nexport const show = () => price\n"
            )
            cli.git("add", ".")
            cli.git("commit", "-qm", "before")
            (repo / "src/main.ts").write_text(
                "import {subtotal as add, slow} from './lib'\nexport const price = add(2) + slow()\n"
            )
            (repo / "src/labels.txt").write_text("source remains numbered\n" * 630)
            cli.git("add", ".")
            cli.git("commit", "-qm", "after")
            (repo / "src/lib.ts").write_text("WORKING_COPY_NOT_IN_SNAPSHOT")
            args = ["start", "--repo", repo, "--base", "HEAD~", "--focus", "--budget", "1000"]
            result = cli.send(*args)
            key, first = result.split("\n", 1)
            run = cli.RUNS / key
            plan = load(run / "input/plan.json")
            self.assertGreater(len(plan["packets"]), 1)
            self.assertEqual(first, cli.send("focus", key, "--budget", "1000"))
            self.assertIn("同じ版", cli.send(*args))
            cli.send(*args, "--brief", result=2)
            common = rendered(key, ["focus"])
            self.assertIn("===== guide", common)
            self.assertEqual(common.count("===== format"), 1)
            covered = 0
            for packet in plan["packets"]:
                pid = packet["id"]
                text = rendered(key, ["focus", pid])
                self.assertIn("===== " + pid + " =====", text)
                self.assertNotIn("===== guide", text)
                self.assertNotIn("===== format", text)
                covered += text.count("source remains numbered")
            self.assertEqual(covered, 630)
            self.assertEqual(rendered(key, ["related", "--index"]), related.index(plan))
            self.assertIn("repo/src/lib.ts:4-86", related.index(plan))
            self.assertIn("repo/src/site.ts", related.index(plan))
            extras = rendered(key, ["related"])
            self.assertIn("return n * 2", extras)
            self.assertIn("show = () => price", extras)
            self.assertNotIn("WORKING_COPY_NOT_IN_SNAPSHOT", extras)
            self.assertNotIn("return 42", extras)
            self.assertIn("return 42", cli.send("read", key, "repo/src/lib.ts:85"))
            self.assertEqual(extras, related.detail(run, plan))
            self.assertEqual(plan["warnings"], [])
            original = {k: v for k, v in plan.items() if k != "related"}
            with patch.object(bundle, "load", return_value=original):
                old = bundle.join(bundle.initial(run))
            for budget in (1000, 2000, 4000, 9000, 24000):
                compact = bundle.join(bundle.initial(run, budget))
                self.assertLessEqual(related.cost(compact), related.cost(old))
                self.assertLessEqual(
                    len(bundle.split_pages(compact, budget)), len(bundle.split_pages(old, budget))
                )
                self.assertEqual(compact.count("source remains numbered"), 630)
            self.assertIn("===== related", bundle.join(bundle.initial(run)))
            self.assertIn("未確認の差分", cli.send("status", key))
            self.assertFalse((run / "work.jsonl").exists())
            self.assertFalse((run / "review/shown.jsonl").exists())
            self.assertFalse((run / "done.json").exists())

    def test_broken_supplement_does_not_block_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "diff.patch").write_text(
                "diff --git a/lib.ts b/lib.ts\n@@ -1 +1 @@\n-const x = 0\n+const x = 1\n"
            )
            dummy = dict(
                related=[{"invalid": True}],
                notes=[],
                units=[],
                questions=[],
                warnings=[],
                claims=[],
            )
            with patch("prreview.prepare.machine", return_value=dummy):
                from prreview import prepare

                plan = prepare.packets(root, {"changed": ["lib.ts"]})
            self.assertEqual(plan["related"], [])
            self.assertIn("関連箇所", plan["warnings"][0])
            self.assertIn("const x = 1", (root / "packets/P1.txt").read_text())

    def test_oversize_excerpts_cannot_erase_packets(self):
        plan = {"related": [True], "claims": []}
        blocks = [("P1", "@@ -1 +1 @@\n" + "+    1 original\n" * 500), ("format", "format")]
        with patch.object(related, "preview", return_value="extra" * 20_000):
            got = bundle.with_preview(None, plan, blocks, 1000)
        self.assertEqual(got, bundle.compact(plan, blocks))
        self.assertEqual(bundle.join(got).count("original"), 500)


if __name__ == "__main__":
    unittest.main(verbosity=2)
