"""No provider, network, live PR or model needed. Synthetic Git fixtures in a temporary directory."""

import concurrent.futures
import datetime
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
from prreview import snapshot, prepare
from prreview.core import board


def send(*args, stdin=None, result=0):
    text = json.dumps(stdin, ensure_ascii=False) if isinstance(stdin, (dict, list)) else stdin
    obj = subprocess.run(
        [str(ROOT / "pr-review"), *map(str, args)],
        input=text,
        text=True,
        cwd=ROOT,
        env={**os.environ, "PR_REVIEW_RUNS": str(RUNS)},
        capture_output=True,
        timeout=60,
    )
    if obj.returncode != result:
        raise AssertionError(f"{args!r}: {obj.returncode} vs {result}\n{obj.stdout}\n{obj.stderr}")
    return obj.stdout.strip() if result == 0 else obj.stderr.strip()


def git(*args, stdin=None):
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(REPO), *args],
        env={
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
        input=stdin,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


def fixture():
    REPO.mkdir()
    git("init", "-q")
    git("config", "user.name", "Local fixture")
    git("config", "user.email", "offline@example.invalid")
    src = REPO / "src"
    src.mkdir()
    ts = src / "items.ts"
    ts.write_text("export function count(x: number[]) {\n  return x.length\n}\n")
    (src / "古い 入口.ts").write_text("export const active = true\n")
    git("add", "--", "src")
    git("commit", "-q", "-m", "fixture A")
    ts.write_text("export function count(x: number[]) {\n  return x.length || x.length + 1\n}\n")
    (src / "古い 入口.ts").unlink()
    (src / "新しい 入口.ts").write_text(
        'import { count } from "./items"\nexport const empty = count([])\n'
    )
    (src / "link.ts").symlink_to("items.ts")
    (src / "not-text.md").write_bytes(b"a\0b")
    (src / "description.md").write_text("Count includes even the items with a zero value.\n")
    (src / "orders.test.ts").write_text("import { count } from './items'\n")
    (src / "rules.json").write_text('{"default": 1}\n')
    (src / "ignored.blob").write_bytes(b"not supported")
    git("add", "--", "src")
    git("commit", "-q", "-m", "fixture B")
    ts.write_text("this local edit is not in the commit\n")
    (src / "local-only.ts").write_text("untracked\n")


def start_again():
    s = send(
        "start",
        "--repo",
        REPO,
        "--base",
        "HEAD~",
        "--title",
        "確認用",
        "--description",
        "項目の数をそのまま表示する。",
        "--new",
    )
    return re.search(r"local-[a-z0-9-]+", s)[0]


def confirm(key, item="chat-1", **extra):
    spec = dict(entry="src/items.ts", symbol="count", basis="desc.md:1",
                problem=dict(args=[[]], expected=0, failure=1),
                control=dict(args=[[1, 2]], expected=2))
    return send("probe", key, item, stdin={**spec, **extra})


def finding(**change):
    d = dict(
        key="count1",
        kind="指摘",
        title="空の一覧でも1件と表示される",
        brief="利用者に余分な1件が表示される。",
        when="一覧が空のとき",
        scope="含まれる",
        fix="件数に1を加えず実際の値を返す。",
        size="数行",
        tests="数行",
        touch=["repo/src/items.ts:2"],
        decide="なし",
        risk="ほかの一覧の表示も変わる。",
        harm="表示・URL がおかしい",
        place="src/items.ts",
        premise="件数を画面に表示する。",
        trouble="利用者が誤解する。",
        happens="空の配列を渡すと1を返す。",
        weight="中",
        recover="画面を開き直しても変わらない。",
        purpose="説明に合わない。",
        before_answer="いいえ",
        before_why="空なら0を返した。",
        before_refs=["before/src/items.ts:2"],
        refs=["repo/src/items.ts:2", "desc.md:1"],
        unsure="なし",
    )
    return {**d, **change}


def about():
    return {"change": "一覧の件数を表示する。", "know": ["空の一覧は0件。"]}


def setUpModule():
    global TMP, RUNS, REPO
    TMP = tempfile.TemporaryDirectory(prefix="pr-test-")
    REPO = Path(TMP.name) / "repo"
    RUNS = Path(TMP.name) / "runs"
    fixture()


def tearDownModule():
    TMP.cleanup()


def demo():
    return send("demo").split()[0]


class Flow(unittest.TestCase):
    def test_01_snapshot_and_submit(self):
        old = git("status", "--porcelain")
        key = start_again()
        base = RUNS / key
        data = json.loads((base / "source.json").read_text())
        self.assertEqual(data["excluded"], 3)
        self.assertEqual(data["nfiles"], 6)
        self.assertIn(
            key,
            send(
                "start",
                "--repo",
                REPO,
                "--base",
                "HEAD~",
                "--title",
                "確認用",
                "--description",
                "項目の数をそのまま表示する。",
            ),
        )
        self.assertTrue((base / "input/plan.json").is_file())
        self.assertIn("古い 入口", send("context", key, "P1"))
        self.assertIn("x.length + 1", send("read", key, "repo/src/items.ts:2"))
        self.assertNotIn(" + 1", send("read", key, "before/src/items.ts:2"))
        self.assertFalse((base / "input/repo/src/local-only.ts").exists())
        self.assertFalse((base / "input/repo/src/link.ts").exists())
        self.assertEqual(old, git("status", "--porcelain"))
        self.assertIn("items.ts", send("context", key, "units"))
        self.assertEqual(data["warnings"], [])
        self.assertIn("受付中", send("status", key))
        send("finish", key, result=2)
        send("next", key, result=2)
        send("read", key, "../input/repo/src/items.ts:1", result=2)
        send("read", key, "before/src/items.ts:5-1", result=2)
        send("read", key, "repo/src/items.ts:4", result=2)
        send("list", "../../other", result=2)
        send("submit", key, stdin='{"about":', result=2)
        send("submit", key, stdin='{"findings":[],"findings":[]}', result=2)
        send("submit", key, stdin={"action": "fix"}, result=2)
        send("submit", key, stdin={"findings": [finding(refs=["repo/src/items.ts:4"])]}, result=2)
        send(
            "submit",
            key,
            stdin={"findings": [finding(before_refs=["repo/src/items.ts:2"])]},
            result=2,
        )
        broken = finding(key="bad", touch=["repo/src/items.ts:0"])
        send(
            "submit",
            key,
            stdin=dict(about=about(), checked=["P1"], findings=[finding(), broken]),
            result=2,
        )
        self.assertIn("P1", send("status", key))
        plan = json.loads((base / "input/plan.json").read_text())
        reqs = [
            {"id": f"問い{n + 1}", "result": "未確認", "note": "決め手がない。"}
            for n in range(len(plan["questions"]))
        ]
        payload = dict(checked=["P1"], findings=[finding(), finding(key="bad")], checks=reqs,
                       omitted=[dict(title="変数名の好み", note="実害がない", refs=[])])
        send("submit", key, stdin=payload)
        send("submit", key, stdin=payload)
        self.assertEqual(len((base / "work.jsonl").read_text().splitlines()), 1)
        self.assertIn("未回答 1件", send("finish", key))
        self.assertIn("検証前", send("list", key, result=2))
        self.assertIn("変数名の好み", send("inspect", key, "T1"))
        self.assertIn("Local fixture", send("history", key, "chat-1", "--repo", REPO))
        send("submit", key, stdin=payload, result=2)
        send("answer", key, "V1", "fix", "直す", result=2)
        self.assertIn("再現済み", confirm(key))
        s = send("next", key)
        self.assertIn("今回の変更", s)
        self.assertIn("V1", s)
        self.assertNotIn("重さ", s)
        self.assertIn("1〜9行", s)
        m = send("more", key, "V1")
        self.assertIn("V2", m)
        self.assertIn("直接のテストあり", m)
        send("mark", key, "V2", "調べた", "動作を確認")
        send("answer", key, "V2", "ask", "作者に聞きたい")
        send("answer", key, "V1", "fix", "前の質問", result=2)
        self.assertIn("chat-1", send("selected", key))
        send("draft", key, "chat-1", stdin="件数は1件多い見込みで合っていますか？")
        self.assertIn("件数は1件多い", send("drafts", key))
        send("change", key, "chat-1", "skip", "今回は見送る")
        self.assertNotIn("件数は1件多い", send("drafts", key))
        send("draft", key, "chat-1", stdin="無効", result=2)
        self.assertEqual(json.loads(send("stats", key))["調べ直した"], 1)
        send("void", key, "chat-1", "押し間違い")
        self.assertNotIn("今回の変更", send("next", key))
        self.assertEqual(old, git("status", "--porcelain"))

    def test_amendment_keeps_other_decision(self):
        key = start_again()
        send(
            "submit",
            key,
            stdin=dict(
                about=about(), checked=["P1"], findings=[finding()], omitted=[dict(title="別の欄の説明", note="今回の変更の対象外", refs=[])]
            ),
        )
        send("finish", key)
        confirm(key)
        card = send("next", key)
        self.assertEqual(send("resume", key), send("list", key))
        send("answer", key, "V1", "fix", "直してほしい")
        send("draft", key, "chat-1", stdin="以前の案")
        send(
            "amend",
            key,
            "chat-1",
            "--reason",
            "根拠を追加",
            stdin={"refs": ["repo/src/items.ts:2500"]},
            result=2,
        )
        self.assertIn("以前の案", send("drafts", key))
        send(
            "amend",
            key,
            "chat-1",
            "--reason",
            "影響先を確認",
            stdin={"brief": "一覧の利用者に加え、管理画面にも影響する。"},
        )
        self.assertNotIn("以前の案", send("drafts", key))
        confirm(key)
        self.assertIn("影響先を確認", send("next", key))
        send("answer", key, "V1", "fix", "古い表示", result=2)
        send("answer", key, "V2", "ask", "質問しよう")
        x = finding(title="新しく判明した表示上の問題")
        x.pop("key")
        send("amend", key, "T1", "--reason", "実害を確認", stdin=x)
        self.assertIn("chat-2", send("list", key, result=2))
        self.assertIn("候補に復帰 → chat-2", send("inspect", key, "T1"))
        self.assertEqual(set(json.loads(send("selected", key))), {"chat-1"})
        confirm(key, "chat-2")
        self.assertIn("chat-2", send("next", key))
        send("amend", key, "T1", "--reason", "再送", stdin=x, result=2)

    def test_skill_and_submission_use_the_same_policy(self):
        def policy(text):
            heading = "## 提出する候補の分け方"
            self.assertIn(heading, text)
            return text.split(heading, 1)[1].split("\n## ", 1)[0].strip()

        rules = policy(send("format"))
        self.assertIn("`omitted`", rules)
        self.assertEqual(rules, policy((ROOT.parent / "SKILL.md").read_text()))

    def test_conditional_harm_keeps_the_fact_to_verify(self):
        key = start_again()
        for title in ("   ", "a" * 121):
            error = send("submit", key, stdin={"omitted": [title]}, result=2)
            self.assertIn("omitted", error)
        conditional = finding(
            title="外部APIが空配列を返すと1件と表示される",
            when="検索結果が0件で外部APIが空配列を返す場合",
            brief="空配列なら利用者は存在しない1件を探すことになる。",
            unsure="空配列が返るか未確認。外部APIの0件時の応答仕様を調べる。",
        )
        send(
            "submit",
            key,
            stdin=dict(
                about=about(),
                checked=["P1"],
                findings=[conditional],
                omitted=[dict(title="変数名の好み", note="好みのみ", refs=[]),
                         dict(title="根拠のない通信遅延の懸念", note="発生条件の裏付けなし", refs=[])],
            ),
        )
        self.assertIn("未回答 1件", send("finish", key))
        confirm(key, condition="APIが空配列を返す場合")
        card = send("next", key)
        self.assertEqual(send("resume", key), send("list", key))
        for field in (
            "brief", "when", "premise", "happens", "trouble", "recover",
            "before_why", "purpose", "fix", "risk", "unsure",
        ):
            self.assertIn(conditional[field], card)
        self.assertNotIn("要確認　", card)
        self.assertNotIn("通信遅延", card)
        self.assertIn("根拠のない通信遅延の懸念", send("list", key))

    def test_unresolved_spec_requires_a_decision(self):
        key = start_again()
        gap = finding(
            kind="抜け",
            title="案内行を件数に含めるか決まっていない",
            decide="案内用の行を表示件数に含めるか",
            undecided="一覧の件数に商品以外の案内行も数えるかが未決。",
            now="商品数に常に1を足して表示する。",
        )
        for field in ("weight", "happens", "recover", "purpose"):
            gap.pop(field)
        for value in (None, "", "　", "なし", " 見つからない。　", "未定"):
            with self.subTest(decide=value):
                bad = gap.copy()
                if value is None:
                    bad.pop("decide")
                else:
                    bad["decide"] = value
                error = send("submit", key, stdin={"findings": [bad]}, result=2)
                self.assertIn("decide", error)
        send("submit", key, stdin=dict(about=about(), checked=["P1"], findings=[gap]))
        self.assertIn("未回答 1件", send("finish", key))
        send("probe", key, "chat-1", stdin=dict(fact="案内行を含むかは説明に記載がない", basis="desc.md:1"))
        card = send("next", key)
        for field in ("premise", "now", "undecided", "decide", "before_why", "risk"):
            self.assertIn(gap[field], card)
        self.assertNotIn("戻し方　", card)
        self.assertEqual(send("resume", key), send("list", key))
        error = send(
            "amend", key, "chat-1", "--reason", "仕様の確認", stdin={"decide": "なし"}, result=2
        )
        self.assertIn("decide", error)
        self.assertEqual(send("resume", key), send("list", key))
        detail = send("more", key, "V1")
        for field in ("undecided", "now"):
            self.assertIn(gap[field], detail)

    def test_pr_with_local_readonly_gh_stub(self):
        # No network. Only a read-only metadata query is permitted by this stub.
        import unittest.mock

        base = git("rev-parse", "HEAD~1")
        head = git("rev-parse", "HEAD")
        git("remote", "add", "origin", "git@github.com:local-unit/example.git")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                f = Path(tmp) / "gh"
                info = dict(
                    number=81,
                    baseRefOid=base,
                    headRefOid=head,
                    title="メタデータから作成",
                    body="件数を返す。",
                    baseRefName="main",
                )
                f.write_text(
                    "#!/usr/bin/env python3\nimport sys\n"
                    "assert sys.argv[1:6]==['pr','view','81','--repo','local-unit/example']\n"
                    "assert 'comments' not in sys.argv[-1]\nprint(" + repr(json.dumps(info)) + ")\n"
                )
                f.chmod(0o700)
                with unittest.mock.patch.dict(
                    os.environ, {"PATH": tmp + os.pathsep + os.environ["PATH"]}
                ):
                    key = send("start", "--repo", REPO, "--pr", "81").split()[0]
                    self.assertTrue(key.startswith("pr81-"))
                    self.assertIn("件数を返す", send("context", key))
                    self.assertEqual(
                        json.loads((RUNS / key / "source.json").read_text())["head"], head
                    )
        finally:
            git("remote", "remove", "origin")

    def test_no_issue_and_idempotent_recovery(self):
        key = start_again()
        plan = json.loads((RUNS / key / "input/plan.json").read_text())
        checks = [
            {"id": f"問い{i + 1}", "result": "未確認", "note": "要件を確認中"}
            for i in range(len(plan["questions"]))
        ]
        send("submit", key, stdin={"about": about(), "checks": checks, "checked": ["P1"]})
        self.assertIn("未回答 0件", send("finish", key))
        self.assertIn("未回答の指摘はありません", send("next", key))
        self.assertEqual(json.loads(send("selected", key)), {})
        send("answer", key, "V1", "tip", "何もない", result=2)

    def test_doc_and_strict_correction(self):
        key = start_again()
        d = finding(
            key="d", size="コードは変えない", touch=["desc.md:1"], fix="どの一覧かを説明に補う"
        )
        bad = {**d, "size": "数行"}
        for _ in range(2):
            send("submit", key, stdin=dict(findings=[bad], checked=["P1"], about=about()), result=2)
        send("finish", key, result=2)
        self.assertIn("P1", send("status", key))
        send("submit", key, stdin=dict(findings=[d], checked=["P1"], about=about()))
        self.assertIn("未回答 1件", send("finish", key))
        send("probe", key, "chat-1", stdin=dict(fact="表示対象の説明がない", basis="desc.md:1"))
        self.assertIn("文書のみ", send("next", key))

    def test_02_answer_only_visible(self):
        key = demo()
        card = send("next", key, "explain-1")
        self.assertIn("V1", card)
        self.assertNotIn("印刷用", card)
        self.assertIn("explain-1", card)
        send("answer", key, "V1", "fix", "表示のほうだけ直す")
        self.assertEqual(list(json.loads(send("selected", key))), ["explain-1"])
        self.assertIn("explain-2", send("list", key))
        g = send("next", key, "explain-2")
        self.assertIn("印刷用の一覧", g)
        send("answer", key, "V2", "hold", "保留する")
        self.assertNotIn("explain-2", send("selected", key))
        self.assertEqual(json.loads(send("stats", key))["保留指摘数"], 1)
        send("change", key, "explain-2", "tip", "参考として")
        self.assertIn("explain-2", send("selected", key))
        self.assertIn("explain-1", send("selected", key))

    def test_first_explanation_is_one_view_without_a_decision(self):
        key = demo()
        first = send("next", key, "explain-1")
        self.assertIn("1. 一覧を開く\n2. 表示対象が0件になる\n3. 空の一覧に「1件」と出る", first)
        self.assertEqual(first.count("空の一覧にも1件あるように見えます。"), 1)
        self.assertNotIn("explain-2", first)
        self.assertNotIn("重さ", first)
        self.assertIn("変更前　", first)
        self.assertIn("戻し方　", first)
        self.assertIn("修正時の注意　", first)
        self.assertIn("根拠", send("inspect", key, "explain-1"))
        self.assertEqual(send("resume", key), send("list", key))
        history = RUNS / key / "review/shown.jsonl"
        self.assertEqual(len(history.read_text().splitlines()), 1)
        self.assertEqual(json.loads(send("selected", key)), {})
        send("answer", key, "V1", "ask", "作者に確認")
        self.assertIn("V2", send("next", key))
        self.assertIn("V3", send("more", key, "V2"))
        self.assertEqual(json.loads(send("stats", key))["答え"], 1)
        send("answer", key, "V3", "skip", "見送る")
        counts = json.loads(send("stats", key))
        self.assertEqual(counts["最初の説明だけ"], 1)
        self.assertEqual(counts["詳しい説明を見た"], 1)
        self.assertEqual(list(json.loads(send("selected", key))), ["explain-1"])

    def test_03_compare_and_separate(self):
        key = demo()
        comp = send("compare", key, "explain-1")
        self.assertIn("explain-1", comp)
        self.assertIn("explain-2", comp)
        self.assertEqual(comp.count("手間　"), 2)
        for s in ["印刷用の一覧", "画面の一覧"]:
            self.assertIn(s, comp)
        send("answer", key, "V1,V2", "tip", "両方 Tips")
        self.assertEqual(json.loads(send("stats", key))["答え"], 1)
        send("change", key, "explain-2", "skip", "印刷のほうは見送る")
        self.assertNotIn("explain-2", send("selected", key))
        self.assertIn("explain-1", send("selected", key))

    def test_04_concurrency(self):
        key = demo()
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            views = list(pool.map(lambda _: send("next", key), range(4)))
        ids = {re.search(r"V\d+", x)[0] for x in views}
        self.assertEqual(len(ids), 4)
        self.assertEqual(sum("今回の変更" in s for s in views), 1)
        send("answer", key, "V1", "skip", "見送り")
        send("answer", key, "V2", "tip", "参考", result=2)
        self.assertEqual(json.loads(send("stats", key))["答え"], 1)

    def test_wait_for_explanation(self):
        key = demo()
        s = send("next", key)
        ident = re.search(r"explain-\d+", s)[0]
        send("later", key, "V1", "どちらに影響するか")
        self.assertNotIn(ident, send("resume", key).splitlines()[0])
        self.assertIn("どちらに影響するか", send("more", key, ident))
        self.assertEqual(json.loads(send("stats", key))["答え"], 0)

    def test_05_stats(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            views = []
            decisions = []
            t = datetime.datetime(2026, 1, 1)
            for i, (mode, duration) in enumerate((("list", 2), ("brief", 8))):
                ref = {"id": str(i), "sha": "x"}
                v = "V" + str(i + 1)
                views.append(dict(v=v, ids=[ref], full=False, mode=mode, time=t.isoformat()))
                t += datetime.timedelta(seconds=duration)
                decisions.append(
                    dict(t="decision", views=[v], shown=[ref], action="Tips", time=t.isoformat())
                )
            for f, rows in (("shown", views), ("decisions", decisions)):
                (root / (f + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in rows))
            st = board.stats(d)
            self.assertEqual(st["1回の秒（真ん中）"], 5)
            self.assertEqual((st["一覧だけ"], st["詳しい説明を見た"]), (1, 0))

    def test_06_input_paths_and_packet_ids(self):
        for s in (
            "../x.ts",
            "x\\z.ts",
            "a.json\nbad.md",
            ".git/x.ts",
            ".env.example.ts",
            "private.pem",
            "credentials-prod.json",
            "foo/.aws/test.ts",
            "foo/.claude/run.sh",
            "a.env.local.md",
        ):
            self.assertFalse(snapshot.allowed(s))
        self.assertEqual("".join(prepare.chunks("a\n" + "b" * 33000)), "a\n" + "b" * 33000)
        key = demo()
        send("next", key)
        f = RUNS / key / "review/shown.jsonl"
        f.write_bytes(f.read_bytes() * 2)
        send("answer", key, "V1", "fix", "修正", result=2)

    def test_07_only_overridden_scope(self):
        key = demo()
        for i in [1, 2]:
            text = send("next", key, "explain-" + str(i))
            self.assertIn("V" + str(i), text)
            self.assertLess(len(text), 600)
            self.assertNotIn("重さ", text)
        send("answer", key, "V2,V1", "tip", "2件だけ")
        self.assertEqual(set(json.loads(send("selected", key))), {"explain-2", "explain-1"})
        send("void", key, "explain-1", "取り消す")
        self.assertEqual(set(json.loads(send("selected", key))), {"explain-2"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
