"""The local preview never posts, substitutes an arbitrary line or loses a topic."""

import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ROOT))
from prreview import comment_labels as labels, demo, evidence, preview, results
from prreview.core import Problem, atomic, load


class Preview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        from unittest.mock import patch
        with patch.object(demo, "RUNS", self.base):
            self.run_dir = demo.create()
        self.info = load(self.run_dir / "source.json")

    def call(self, *args, ok=True):
        p = subprocess.run([ROOT / "pr-review", "preview", self.run_dir.name, *args], capture_output=True,
                           text=True, env=dict(os.environ, PR_REVIEW_RUNS=str(self.base)))
        self.assertEqual(p.returncode, 0 if ok else 2, p.stderr)
        return p.stdout.strip()

    def test_all_ten_and_old_views(self):
        def render(axis, confirmed=True, text="例", total=10):
            topic = dict(title=text, category=results.CONFIRMED if confirmed else evidence.UNKNOWN)
            return labels.classify(topic, [dict(axis=axis)], {}, total)["category"]
        for axis in "ACD":
            self.assertEqual(render(axis), "MUST")
            self.assertEqual(render(axis, False), "CHECK")
        for axis in "BHI":
            self.assertEqual(render(axis, text="共通化を検討"), "IMO")
        for axis in "EFG":
            self.assertEqual(render(axis), "IMO")
            self.assertEqual(render(axis, text="同じ処理を共通化"), "PROPOSAL")
        self.assertEqual(render("J"), "NITS")
        for extra in "ABH":
            axes = [dict(axis="J"), dict(axis=extra)]
            self.assertEqual(labels.classify(dict(text="Tab移動"), axes, {}, 10)["category"], "NITS")
        self.assertEqual(render("A", text="キーボードの操作", total=9), "NITS")
        self.assertEqual(render("A", text="キーボードの操作"), "MUST")
        self.assertEqual(render("C", text="読み上げに情報が出る", total=9), "MUST")
        self.assertEqual(labels.classify(dict(text="確認する"), [], {}, 0)["category"], "CHECK")

    def test_mock_dependent_result_stays_visible_without_endorsement(self):
        finding = dict(id="chat-1", title="処理失敗", category=evidence.UNKNOWN, state=evidence.UNKNOWN,
                       reason="モック <driver> に結果が依存しています。", mockBlocked=True)
        data = dict(run="demo", head="h", findings=[finding], title="表示", change="動作",
                    questions=[], omitted=[], views=[dict(axis="C", result="論点", targets=["chat-1"], refs=[])])
        audit = dict(value="指摘する", fact="成立", reason="修正が必要", refs=["repo/x:1", "repo/x:2"],
                     correction=dict(kind="ignored_write", operation="repo/x:1", outcome="repo/x:2"))
        for axis in "ABCDEFGHIJ":
            grade = labels.classify(finding, [dict(axis=axis)], {}, 10)
            self.assertEqual(grade["category"], "CHECK")
        rows = list(preview._topic_rows(data, {"chat-1": audit}))
        self.assertEqual(rows[0]["category"], "CHECK")
        self.assertEqual(rows[0]["auditNote"], audit["reason"])
        request = preview.packet(data, rows)
        item, = request["items"]
        tied = labels.classify(finding, [{"axis":"A"}, {"axis":"J"}], {}, 10)
        self.assertEqual((tied["primary"], tied["category"]), ("J", "CHECK"))
        self.assertTrue(item["mockBlocked"])
        self.assertIn(finding["reason"], item["reason"])
        self.assertIn("再検証", item["reason"])
        self.assertEqual(item["category"], "要確認")
        self.assertIsNone(item["correction"])
        page = preview.model({}, data, rows, None, [])
        self.assertEqual(page["summary"]["MUST"], 0)
        self.assertIn("&lt;driver&gt;", preview._readonly(page))

    def test_assessment_id_version_and_proof(self):
        check = dict(id="相談1", value="指摘する", fact="一部成立", reason="作成できても保存できない",
                     refs=["repo/items.ts:1", "repo/items.ts:2"])
        raw = dict(run=self.run_dir.name, base=None, head=None, items=[check])

        def inspect():
            audit = preview.assessments(self.run_dir, self.info, ["相談1"], raw)["相談1"]
            return labels.classify(dict(text="修正前の仮説"), [dict(axis="B")], audit, 9)["category"]
        self.assertEqual(inspect(), "IMO")
        check["correction"] = dict(operation="repo/items.ts:1", outcome="repo/items.ts:2", kind="ignored_write")
        self.assertEqual(inspect(), "MUST")
        check["correction"]["outcome"] = "repo/items.ts:1"
        with self.assertRaises(Problem):
            inspect()
        del check["correction"]
        raw["head"] = "other"
        with self.assertRaises(Problem):
            inspect()
        raw["head"] = None
        check["refs"] = ["repo/items.ts:2000"]
        with self.assertRaises(Problem):
            inspect()

    def test_real_lines_only(self):
        files = []
        patch = ("diff --git a/x y b/x y\n--- a/x y\n+++ b/x y\n@@ -7,2 +7,3 @@\n"
                 " same\n-old\n+first\n+second\n")
        preview.prepare.numbered(patch, ["x y"], collect_diff=files)
        changes = preview._locations(files)

        def locate(*refs):
            return preview._anchors(dict(refs=refs, original="文", auditNote="", correction=None), changes, set())
        self.assertEqual(locate("before/x y:8"), [dict(file="x y", line=8, side="LEFT")])
        self.assertEqual(locate("repo/x y:8-9", "repo/x y:9"), [dict(file="x y", line=9, side="RIGHT")])
        self.assertEqual(locate("repo/x y:7", "repo/missing:2"), [])
        atomic(self.run_dir / "input/diff.patch", patch)
        with self.assertRaises(Problem):
            preview._files(self.run_dir, {"patch_sha256":"unknown"})

    def test_cli_inventory_no_loss_and_no_effect_on_ledger(self):
        before = results.build(self.run_dir)
        request = json.loads(self.call("--packet"))
        self.assertEqual([c["id"] for c in request["items"]], [c["id"] for c in before["findings"]])
        raw = dict(fingerprint=request["fingerprint"],
                   drafts=[dict(id=i["id"], title="題", impact="影響", mechanism="原因",
                                request="</script><script>bad()</script>") for i in request["items"]])
        path = self.base / "draft.json"
        atomic(path, raw)
        default = Path(self.call())
        dest = Path(self.call("--drafts", path))
        self.assertEqual(default, dest)
        self.assertEqual(dest.name, "index.html")
        self.assertEqual(list(dest.parent.glob("*.html")), [dest])
        self.assertEqual(dest.stat().st_mode & 0o077, 0)
        html = dest.read_text()
        self.assertNotIn("<script>bad()", html)
        static = re.search(r"<noscript>(.*?)</noscript>", html, re.S)[1]
        self.assertEqual(static.count("<article"), len(raw["drafts"]))
        self.assertIn("&lt;/script&gt;", static)
        data = json.loads(re.search(r'<script type="application/json" id="input">(.*?)</script>',html,re.S)[1])
        self.assertTrue(data["hasDrafts"])
        self.assertEqual(data["reviews"][0]["body"], "影響\n\n原因\n</script><script>bad()</script>")
        self.assertEqual(len(data["reviews"]), 2)
        for bad in [dict(raw, drafts=raw["drafts"][:1]), dict(raw, drafts=raw["drafts"][:1]*2),
                    dict(raw, fingerprint="mismatch"), dict(raw, drafts=[])]:
            atomic(path, bad)
            self.call("--drafts", path, ok=False)
        for key, value in (("category", "MUST"), ("title", " "), ("impact", "[IMO] 例")):
            bad = copy.deepcopy(raw)
            bad["drafts"][0][key] = value
            atomic(path, bad)
            self.call("--drafts", path, ok=False)
        self.assertEqual(results.build(self.run_dir), before)
        self.assertEqual(dest.read_text(), html)

    def test_one_file_and_reuse_drafts_without_rewriting_an_unchanged_page(self):
        request = json.loads(self.call("--packet"))
        drafts = dict(fingerprint=request["fingerprint"], drafts=[
            dict(id=x["id"], title="同じ候補", impact="説明", mechanism="原因", request="依頼")
            for x in request["items"]])
        path = self.base / "drafts.json"
        atomic(path,drafts)
        target = Path(self.call("--drafts",path))
        first = target.read_bytes()
        os.utime(target,(1000,1000))
        self.assertEqual(Path(self.call()),target)
        self.assertEqual(target.stat().st_mtime,1000)
        self.assertEqual(target.read_bytes(),first)
        drafts["drafts"][0]["impact"] = "影響の再確認"
        atomic(path,drafts)
        self.assertEqual(Path(self.call("--drafts",path)),target)
        def parse(page):
            return json.loads(re.search(r'<script type="application/json" id="input">(.*?)</script>', page, re.S)[1])
        a,b = parse(first.decode()),parse(target.read_text())
        self.assertEqual(a["storageId"],b["storageId"])
        self.assertNotEqual(a["reviews"][0]["revision"],b["reviews"][0]["revision"])
        self.assertEqual(a["reviews"][1]["revision"],b["reviews"][1]["revision"])
        self.assertIn("影響の再確認",b["reviews"][0]["body"])
        self.assertEqual(list(target.parent.glob("*.html")),[target])
        target.unlink()
        target.symlink_to(path)
        self.call("--drafts",path,ok=False)
        self.assertEqual(load(path),drafts)

    def test_different_reviews_never_share_a_file_even_on_the_same_pr(self):
        from unittest.mock import patch
        with patch.object(demo, "RUNS", self.base):
            other = demo.create()
        keys = []
        for run, number in [(self.run_dir, 12), (other, 12)]:
            meta = load(run / "source.json")
            atomic(run / "source.json", dict(meta, number=number))
            out = subprocess.check_output([ROOT/"pr-review","preview",run.name], text=True,
                                          env=dict(os.environ,PR_REVIEW_RUNS=str(self.base)))
            page = Path(out.strip())
            self.assertEqual(page, run.resolve() / "preview/index.html")
            keys.append((page, page.read_bytes()))
        self.assertNotEqual(keys[0][0],keys[1][0])
        self.assertEqual(keys[0][0].read_bytes(),keys[0][1])
        self.assertNotEqual(keys[0][1],keys[1][1])

    def test_thread_is_explicit_and_never_part_of_the_draft_packet(self):
        from unittest.mock import patch
        import uuid
        thread = str(uuid.uuid4())
        with patch.dict(os.environ,CODEX_THREAD_ID=thread):
            default = Path(self.call())
            plain = default.read_text()
            self.assertNotIn(thread,plain)
            self.assertNotIn(thread,self.call("--packet"))
            self.assertEqual(Path(self.call("--link-chat")),default)
            self.assertIn(thread,default.read_text())
            self.assertEqual(Path(self.call()),default)
            self.assertEqual(default.read_text(),plain)
        with patch.dict(os.environ,CODEX_THREAD_ID="invalid?prompt=unsafe"):
            self.call("--link-chat",ok=False)
            self.assertEqual(default.read_text(),plain)

    def test_v134_packet_is_readable_and_not_transferable_to_another_review(self):
        info = results.build(self.run_dir)
        rows = list(preview._topic_rows(info,{}))
        for r in rows:
            r.update(axisName="改修後に不具合が発生している可能性",axes=["改修後に不具合が発生している可能性"])
        prior = preview.packet(info,preview._previous_labels(rows))
        self.assertTrue(all(x["axis"]=="現在の不具合" for x in prior["items"]))
        self.assertNotEqual(prior["fingerprint"],preview.packet(info,rows)["fingerprint"])
        self.assertNotEqual(prior["fingerprint"],preview.packet(dict(info,run="a-second-review"),
                                                               preview._previous_labels(rows))["fingerprint"])

    def test_rejected_duplicate_key(self):
        file = self.base / "input.json"
        file.write_text('{"drafts":[],"drafts":[]}')
        with self.assertRaises(Problem):
            preview._load_file(file)


@unittest.skipUnless((ROOT.parent / ".deps/graph-python/ladybug/__init__.py").is_file(),
                     "install the pinned optional graph runtime with scripts/install_graph.py")
class GraphPreview(unittest.TestCase):
    def test_new_consultation_from_j_to_editable_page(self):
        import test_cli as cli
        from nine_fixture import views

        cli.setUpModule()
        self.addCleanup(cli.tearDownModule)
        (cli.REPO / "src/Choice.tsx").write_text(
            "export const Choice = ({pick}: Props) => <div onClick={pick}>選択</div>\n")
        cli.git("add", "--", "src/Choice.tsx")
        cli.git("commit", "-q", "-m", "add option")
        first = cli.send("start", "--graph", "--repo", cli.REPO, "--base", "HEAD~", "--brief")
        key = first.split()[0]
        token = lambda s: re.search(r"受付符号 ([a-f0-9]{16})", s)[1]
        page = cli.send("submit", key, stdin=dict(turn=token(first), about=dict(change="選択欄を追加。", know=[])))
        self.assertIn("今回の対象 E1", page)
        cells = views("E1", value="選択方法")
        cells["E1"]["J"] = dict(result="論点", note="クリックだけを扱う div にフォーカスできない。",
                                  topics=["相談1"], refs=[1])
        topic = dict(result="論点", note="マウスなしで項目を選べない。", topics=["相談1"])
        cli.send("submit", key, stdin=dict(turn=token(page), reviews={"E1":topic},
                 consultations={"相談1":"同じ操作をキーでも提供するか。"}, views=cells))
        cli.send("finish", key)
        packet = json.loads(cli.send("preview", key, "--packet"))
        self.assertEqual(packet["items"][0]["category"], "NITS")
        drafts = [dict(id="相談1", title="選択欄の操作", impact="キー操作では選べません。",
                       mechanism="現在はクリックだけを扱います。", request="ボタンにしませんか？")]
        path = cli.send("preview", key, "--drafts", "-", stdin=dict(fingerprint=packet["fingerprint"], drafts=drafts))
        html = Path(path).read_text()
        page = json.loads(re.search(r'<script type="application/json" id="input">(.*?)</script>', html, re.S)[1])
        self.assertEqual(page["viewCount"], 10)
        self.assertEqual(page["summary"]["NITS"], 1)
        self.assertEqual(len(page["unresolved"]), 9)
        self.assertEqual(page["reviews"][0]["line"], 1)
        self.assertIn(drafts[0]["request"], page["reviews"][0]["body"])


if __name__ == "__main__":
    unittest.main()
