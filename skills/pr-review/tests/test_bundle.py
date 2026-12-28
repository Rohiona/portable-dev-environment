"""Lossless paging & combined workflow. Only generated fixtures in temporary dirs."""

import json
from pathlib import Path
import re
import sys
import unittest
import tempfile

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(ROOT), str(ROOT.parent / "tests")]
import test_cli as cli
from prreview import bundle, batch
from prreview.core import load


def body(text, index):
    head, mid = text.split("\n", 1)
    content, end = mid.rsplit("\n", 1)
    match = re.match(r"【資料 (\d+)/(\d+)】", head)
    assert match and int(match[1]) == index
    assert end.startswith(f"【資料ここまで {index}/{match[2]}】")
    return content, int(match[2])


class Bundle(unittest.TestCase):
    def test_split(self):
        for value in [
            "",
            "日本語🌕" * 3000,
            "x" * 30000,
            "   \n\n" * 5000,
            "a\n" * 2300 + "w" * 10000 + "\n最後。",
        ]:
            parts = bundle.split_pages(value, 1000)
            self.assertEqual("".join(parts), value)
            for i, part in enumerate(parts, 1):
                self.assertEqual(body(bundle.display(parts, "demo", i, 1000), i)[0], part)
                self.assertLessEqual(sum(3 if c.isascii() else 11 for c in part), 10000)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli.REPO = Path(tmp) / "repo"
            cli.RUNS = Path(tmp) / "runs"
            cli.fixture()
            args = [
                "start",
                "--repo",
                cli.REPO,
                "--base",
                "HEAD~",
                "--description",
                "変更を確認する。",
                "--brief",
                "--budget",
                "1000",
            ]
            key, page = cli.send(*args).split("\n", 1)
            run = cli.RUNS / key
            content, n = body(page, 1)
            self.assertGreater(n, 1)
            for i in range(2, n + 1):
                content += body(cli.send("brief", key, "--page", i, "--budget", "1000"), i)[0]
            blocks = bundle.initial(run)
            self.assertEqual(content, "\n\n".join(f"===== {k} =====\n{t}" for k, t in blocks))
            self.assertIn("同じ版", cli.send(*args))
            self.assertIn("未確認の差分", cli.send("status", key))
            self.assertNotIn("local-only.ts", content)
            cli.send("brief", key, "--page", n + 1, result=2)
            cli.send("brief", key, "--budget", 10, result=2)
            raw = "".join(f"語 {i:04d}  \n" for i in range(1600))
            f = run / "input/repo/src/guide.md"
            f.write_text(raw)
            payload = {
                "read": [
                    "repo/src/guide.md:1-9999",
                    "repo/src/guide.md:2-500",
                    "before/src/items.ts:1-3",
                ],
                "search": [{"pattern": "語", "paths": ["repo/src/guide.md"]}],
            }
            first = cli.send("batch", key, "--budget", 1000, stdin=payload)
            key2 = re.search(r"--reuse ([a-f0-9]{24})", first)[1]
            text, n = body(first, 1)
            for i in range(2, n + 1):
                text += body(
                    cli.send("batch", key, "--budget", "1000", "--reuse", key2, "--page", i), i
                )[0]
            lines, errs = batch.collect(run, payload)
            self.assertEqual(text, "\n".join([*("注意　" + s for s in errs), *lines]))
            self.assertEqual(text.count("語 0100"), 1)
            self.assertIn("before/src/items.ts", text)
            self.assertIn("全1600行", text)
            self.assertEqual(len(list((run / "batch-requests").glob("*.json"))), 1)
            cli.send("batch", key, "--reuse", "../input", result=2)
            cli.send("batch", key, "--reuse", "0" * 24, result=2)
            f.write_text(raw + "different\n")
            cli.send("batch", key, "--reuse", key2, "--page", "2", "--budget", "1000", result=2)
            self.assertIn("未確認の差分", cli.send("status", key))
            p = load(run / "input/plan.json")
            packet = dict(
                about=cli.about(),
                findings=[cli.finding()],
                checked=[x["id"] for x in p["packets"]],
                checks=[
                    dict(id=f"問い{i + 1}", result="未確認", note="テスト入力のため保留")
                    for i, _ in enumerate(p["questions"])
                ],
            )
            result = cli.send("submit", key, "--finish", stdin=packet)
            self.assertIn("未回答 1件", result)
            self.assertFalse(json.loads(cli.send("selected", key)))
            self.assertIn("同じ版", cli.send(*args))
            self.assertNotIn("===== overview", cli.send(*args))
            cli.confirm(key)
            self.assertIn("V1", cli.send("next", key))


if __name__ == "__main__":
    unittest.main(verbosity=2)
