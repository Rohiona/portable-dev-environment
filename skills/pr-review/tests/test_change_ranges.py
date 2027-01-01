"""Only synthetic patches and in-memory review plans."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import change_ranges, prepare
from prreview.core import Problem


def numbered(content):
    return prepare.numbered("diff --git a/a.ts b/a.ts\n" + content, ["a.ts"])


class ChangeRanges(unittest.TestCase):
    def test_each_changed_line_once_without_context(self):
        files = numbered(
            "@@ -2,6 +2,7 @@\n same\n-\n-  old();  \n+{\n+  // comment\n+  newValue();  \n"
            " same\n-removed\n+\n same\n@@ -100000 +100001,0 @@\n-last\n"
        )
        self.assertEqual(change_ranges.ranges(files), [dict(file="a.ts", ranges=[
            dict(side="before", start=3, end=4, sampleLine=4, sample="old();"),
            dict(side="repo", start=3, end=5, sampleLine=5, sample="newValue();"),
            dict(side="before", start=6, end=6, sampleLine=6, sample="removed"),
            dict(side="repo", start=7, end=7, sampleLine=7, sample=""),
            dict(side="before", start=100000, end=100000, sampleLine=100000, sample="last"),
        ])])

    def test_each_side_coalesces_independently(self):
        files = numbered("@@ -1,2 +1,2 @@\n-abc\n+xyz\n-def\n+uvw\n")
        self.assertEqual(change_ranges.ranges(files)[0]["ranges"], [
            dict(side="before", start=1, end=2, sampleLine=1, sample="abc"),
            dict(side="repo", start=1, end=2, sampleLine=1, sample="xyz"),
        ])

    def test_no_text_files_and_non_code_files_keep_order(self):
        text = "あ" * 121
        files = prepare.numbered(
            "diff --git a/z.bin b/z.bin\nBinary files a/z.bin and b/z.bin differ\n"
            "diff --git a/doc.md b/doc.md\n@@ -0,0 +1 @@\n+" + text + "\n"
            "diff --git a/a.py b/a.py\nold mode 100644\nnew mode 100755\n",
            ["z.bin", "doc.md", "a.py"],
        )
        self.assertEqual(change_ranges.ranges(files), [
            dict(file="z.bin", ranges=[]),
            dict(file="doc.md", ranges=[
                dict(side="repo", start=1, end=1, sampleLine=1, sample=text[:120]),
            ]),
            dict(file="a.py", ranges=[]),
        ])

    def test_reject_inconsistent_numbered_input(self):
        files = numbered("@@ -1 +1 @@\n-x\n+y\n")
        for invalid in (files * 2, [("a.ts", 0, 1, "", files[0][-1])],
                        numbered("@@ -0,0 +0 @@\n+y\n"),
                        numbered("@@ -1 +1,0 @@\n-x\n@@ -1 +1,0 @@\n-y\n")):
            with self.subTest(invalid=invalid), self.assertRaises(Problem):
                change_ranges.ranges(invalid)

    def test_restore_rejects_invalid_spans_even_with_matching_counts(self):
        plan = [dict(file="a.ts", added=2, deleted=0)]
        run = dict(side="repo", start=1, end=2, sampleLine=1, sample="x")
        first = dict(run, end=1)
        row = dict(file="a.ts", ranges=[run])
        change_ranges.validate(plan, [row])
        bad = [[], [dict(row, file="b.ts")], [row, row], [None], [dict(row, ranges=[first, first])],
               [dict(row, ranges=[first, dict(run, start=2, sampleLine=2)])]]
        for patch in (dict(start=0, end=1), dict(end=0), dict(start=True), dict(sampleLine=3),
                      dict(side="before"), dict(side="other"), dict(sample="x\ny"), dict(sample="x"*121)):
            bad.append([dict(row, ranges=[dict(run, **patch)])])
        for changes in bad:
            with self.subTest(changes=changes), self.assertRaises(Problem):
                change_ranges.validate(plan, changes)


if __name__ == "__main__":
    unittest.main()
