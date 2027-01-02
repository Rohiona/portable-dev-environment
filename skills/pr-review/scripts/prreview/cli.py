"""pr-review command. All run operations are local and serialized; there is no post command."""

import argparse
import os
import sys
from . import __version__, results, improvements, dialogue as ui, prepare, intake, bundle, focus, evidence, budget, usage, meter
from .core import (
    ROOT,
    RUNS,
    Problem,
    board,
    code_root,
    json_text,
    lines,
    load,
    lock,
    require,
    run_dir,
    store_dir,
    validated_board,
)
from .snapshot import project_folder, git, rev, allowed
from .projects import slug
from .health import doctor, verify
from . import sequence
import re


def parser():
    p = argparse.ArgumentParser(
        prog="pr-review",
        description="変更を調べ、チャットで判断を記録します。外部への投稿機能はありません。",
    )
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")
    new = sub.add_parser("start", help="Git の2版、または指定した GitHub PR を準備")
    new.add_argument("--repo", default=".", help="リポジトリのルートまたは ~/Projects 直下の名前")
    target = new.add_mutually_exclusive_group(required=True)
    target.add_argument("--base", help="比較元のブランチかコミット")
    target.add_argument(
        "--pr", type=int, help="GitHub PR 番号。指定時だけ gh で題・説明・対象の版を読む"
    )
    new.add_argument("--head", help="比較先。既定は HEAD")
    new.add_argument("--title")
    new.add_argument("--description", help="ローカル比較の説明文")
    new.add_argument(
        "--fetch",
        action="store_true",
        help="PR の版が手元にないときだけ、GitHub から一時領域に取得",
    )
    new.add_argument("--graph", action="store_true",
                     help="LadybugDB から変更の要点と機械の問いを抽出する。詳細は必要時に取得")
    new.add_argument("--evidence-steps", action="store_true",
                     help="試行用。--graph の順送りで根拠ごとの確認を必須にする")
    new.add_argument("--impact", action="store_true",
                     help="従来形式で変更前後の値の流れ・JSX の目次と8観点の確認資料を作る")
    new.add_argument("--new", action="store_true", help="同じ版でも、新しいレビューとして開始")
    style = new.add_mutually_exclusive_group()
    style.add_argument("--focus", action="store_true", help="分担用に共通の資料と担当一覧を表示")
    style.add_argument("--brief", action="store_true", help="開始時に資料を提示。--graph は1件ずつ進む")
    new.add_argument("--budget", type=int, default=bundle.BUDGET, help="初期資料の1ページの概算量")
    sub.add_parser("demo", help="架空のデータで練習用の回を作成")
    sessions = sub.add_parser("sessions", help="保存したレビューの一覧")
    sessions.add_argument("--repo", help="リポジトリ名で絞り込む")
    q = sub.add_parser("improvements", help="未確認の改善課題を回またはプロジェクトごとに表示")
    q.add_argument("review", nargs="?", metavar="REVIEW")
    q.add_argument("--repo", help="指定したリポジトリの保存済みの回をまとめて確認")
    q.add_argument("--json", action="store_true", help="改善課題と検証段階ごとの件数をJSONで返す")
    sub.add_parser("format", help="報告の形式。ID で保存した回の書式を選ぶ").add_argument("review", nargs="?")
    sub.add_parser("verify", help="ローカルで解析器と提出書式の動作を確認")
    sub.add_parser("doctor", help="依存関係と途中で切れた記録の点検")

    def command(key, desc):
        q = sub.add_parser(key, help=desc)
        q.add_argument("run", metavar="REVIEW")
        return q

    q = command("libraries", "変更前後の外部ライブラリの設定と出力を手元の型宣言から調査")
    q.add_argument("--repo", required=True, help="依存を導入済みの対象リポジトリ")
    q.add_argument("--json", action="store_true")
    for name, help_text in (
        ("brief", "現在の資料を表示。順送りでは回答を受理すると次に進む"),
        ("focus", "分担用の共通資料または E1 等の担当分を表示"),
        ("related", "AST の関連箇所を抜粋。--index で参照元と定義の範囲を表示"),
        ("batch", "複数の検索と行取得をまとめて表示"),
    ):
        q = command(name, help_text)
        q.add_argument("--page", type=int, default=1)
        q.add_argument(
            "--budget", type=int, default=bundle.BUDGET, help="1ページの概算量（1000〜24000）"
        )
        if name in ("focus", "related"):
            q.add_argument("part", metavar="PACKET", nargs="?")
        if name == "related":
            q.add_argument("--index", action="store_true", help="位置の一覧を表示")
        if name == "batch":
            q.add_argument("--reuse", help="ページの続きに使う取得番号")
    q = command("graph", "解析グラフを読み直し、資料と問いの一致を検査")
    q.add_argument("--json", action="store_true", help="変更前後の件数・経路・問いと根拠を表示")
    q = command("context", "差分の束、関連箇所、機械の問い、仕様の確認")
    q.add_argument(
        "topic",
        nargs="?",
        default="overview",
        help="overview / inventory / builds / ci / architecture / dry / slices / S1 / graph / contracts / whole / libs / Lib1 / Q1 / extract / E1 / views / ledger / impact / G01 / index / I01 / R001 / references / V001 / guide / P1 … / claims / units / questions",
    )
    q.add_argument("--page", type=int, default=1)
    command("read", "変更前後の行を取り出す").add_argument(
        "refs", nargs="+", help="repo/パス:開始-終了、before/パス:行、desc.md:行"
    )
    q = command("history", "指定した指摘の行を最後に触った日時・人を手元で調べる")
    q.add_argument("item")
    q.add_argument("--repo", required=True)
    q = command("submit", "標準入力のJSONを検証して記録。再送可")
    mode = q.add_mutually_exclusive_group()
    mode.add_argument("--part", help="指定した分担分だけを提出。共通の about と確定は取りまとめ役が行う")
    mode.add_argument(
        "--finish", action="store_true", help="受理・不足の検査・完了・状態確認をまとめる"
    )
    command("finish", "不足を検査し、レビュー結果を固定")
    q = command("budget", "検証の準備からの累計時間と本人の続行・中断の判断を管理")
    q.add_argument(
        "operation", nargs="?", default="status",
        choices=("status", "start", "end", "continue", "pause", "resume"),
    )
    q.add_argument("words", nargs="?", help="continue / pause / resume の本人の発言")
    q.add_argument("--tokens", type=int, help="この回の検証の新規入出力の累計（キャッシュを除く）")
    q = command("usage", "新規入出力の内訳、台本の修正、未確認の件数と理由をJSON表示")
    q.add_argument("--collect", choices=meter.PROVIDERS, help="専用レビュー1回分の完了ログを標準入力から自動集計")
    for key, label in usage.REPORTS.items():
        q.add_argument(
            "--" + key, type=usage.tokens, metavar="IN/OUT",
            help=label + "の新規入出力の累計（入力/出力 または 合計、キャッシュ除外）",
        )
    q = command("evidence", "判断前の検証状況。指摘ID付きなら台本と観測履歴をJSON表示")
    q.add_argument("item", nargs="?")
    q = command("compare-dry", "重複候補の2つの処理に同じ入力を渡す。JSONを標準入力で指定")
    q.add_argument("pair", help="context ID dry の D番号")
    q = command("ui-preview", "模擬画面で操作を試す。JSONを標準入力で指定")
    q.add_argument("--full", action="store_true", help="各操作での状態も表示")
    command("tests", "指摘に関係する既存テストの候補と経路を表示").add_argument("item")
    q.add_argument("--item", help="Jest の環境を確認した指摘ID")
    q.add_argument("--jest-repo", metavar="DIR", help="Jest の固定依存を再確認する対象リポジトリ")
    q = command("probe", "固定した方法で問題条件と対照を再実行。台本のJSONは標準入力")
    q.add_argument("item")
    q.add_argument("--jest-repo", metavar="DIR", help="内容を確認した信頼済みのテストを、指定したリポジトリのローカル依存で実行")
    q.add_argument("--replay", action="store_true", help="保存した台本を再使用")
    q = command("reopen", "本人の指示で反証済みの指摘を再調査へ戻す")
    q.add_argument("item")
    q.add_argument("--reason", required=True)
    q = command("defer", "本人の指示で、検証で結論が出ていない指摘を未確認のまま保留にする")
    q.add_argument("item")
    q.add_argument("--reason", required=True)
    command("status", "抜けがないか確認")
    for k in ("list", "resume"):
        q = command(k, "指摘・候補外・重複・機械の問いを全件照合して一覧表示")
        q.add_argument("--json", action="store_true", help="照合済みの一覧をJSONで返す")
    q = command("preview", "全件のコメント区分と文面を手元のHTMLで確認・編集")
    q.add_argument("--link-chat", action="store_true", help="ローカルHTMLに現在のCodexの会話を開くリンクを付ける")
    q.add_argument("--assessment", metavar="JSON", help="同じ回・同じ版の独立検証記録")
    mode = q.add_mutually_exclusive_group()
    mode.add_argument("--packet", action="store_true", help="文面作成に必要な資料をJSONで表示")
    mode.add_argument("--drafts", metavar="JSON", help="全件の文面を照合して表示。- は標準入力")
    q = command("amend", "新しい事実で1件だけ訂正、または対象外の題を復帰。標準入力のJSONを使用")
    q.add_argument("item")
    q.add_argument("--reason", required=True)
    command("stats", "時間・回答経路を集計")
    command("intro", "今回の変更と前提")
    q = command("next", "次の未回答を、経緯・影響・修正の手間と一緒に1件表示")
    q.add_argument("item", nargs="?")
    for k, h in (
        ("more", "表示の詳細"),
        ("compare", "近い候補を手間ごとに比較"),
    ):
        command(k, h).add_argument("item")
    q = sub.add_parser("inspect", help="指摘・設計相談・問い・候補外の根拠を再確認")
    q.add_argument("run", metavar="REVIEW[/ITEM]", help="レビューID、またはプレビューからコピーしたID")
    q.add_argument("item", nargs="?", metavar="ITEM", help="レビューIDと別に指定する場合の候補ID")
    actions = [*ui.ACTIONS, *board.ACT]
    for k, h in (
        ("choose", "本人が指定した確認済みの指摘IDだけに判断を記録"),
        ("answer", "旧形式の表示番号への回答を記録"),
        ("change", "指摘IDを指定して変更"),
    ):
        q = command(k, h)
        q.add_argument("target", metavar="VIEW" if k == "answer" else "ITEM")
        q.add_argument("action", choices=actions)
        q.add_argument("words", help="本人の発言")
    q = command("later", "判断せず追加説明を次の周に回す")
    q.add_argument("view")
    q.add_argument("note", nargs="?", default="")
    q = command("void", "指摘IDを指定して回答を取り消す")
    q.add_argument("target")
    q.add_argument("words")
    q = command("split", "1つのグループから指摘を分ける")
    q.add_argument("view")
    q.add_argument("ids", nargs="+")
    q = command("mark", "調査・訂正・本人が申告した判断変更を記録")
    q.add_argument("view")
    q.add_argument("what", choices=board.MARK)
    q.add_argument("note")
    command("selected", "判断済みのうち文案を作るものだけJSONで取得")
    command("draft", "選ばれた1件の文案を標準入力から保存").add_argument("item")
    command("drafts", "現在の判断に合う文案だけ表示")
    return p


def history(run, item, folder):
    b = validated_board(run)
    require(item in b["X"], "指摘IDがありません。")
    repo = project_folder(folder)
    head = load(run / "source.json")["head"]
    rev(repo, head)
    out = ["行の最終変更です。不具合の発生時点や確認相手を断定できません。"]
    for r in b["X"][item]["body"]["refs"][:10]:
        m = intake.REF.fullmatch(r)
        if not m or m[1] == "before" or (not m[1] and m[2] == "desc.md") or not allowed(m[2]):
            continue
        a = int(m[3])
        n = min(a + 19, int(m[4] or a))
        data = git(repo, "blame", "--line-porcelain", "-L", f"{a},{n}", head, "--", m[2]).decode(
            errors="replace"
        )
        name = oid = ""
        import datetime as dt

        for s in data.splitlines():
            if re.match(r"^[0-9a-f]{40,64} ", s):
                oid = s.split()[0][:9]
            if s.startswith("author "):
                name = s[7:]
            if s.startswith("author-time "):
                t = dt.datetime.fromtimestamp(int(s[12:]), dt.timezone.utc).date()
                row = f"{m[2]}:{a}-{n}　{oid}　{t} UTC　{name}"
                if row not in out:
                    out.append(row)
    return "\n".join(out) if len(out) > 1 else "この指摘で調べられる行はありません。"


def dispatch(args):
    if args.command == "inspect":
        if args.item is None:
            args.run, _, args.item = args.run.partition("/")
        require(args.run and args.item and "/" not in args.item and "/" not in args.run,
                "レビューID/候補ID または レビューID 候補ID を指定してください。")
    if hasattr(args, "run"):
        run = run_dir(args.run)
        if args.command == "usage" and args.collect:
            require(all(getattr(args, k) is None for k in usage.REPORTS),
                    "自動計測と数値の指定を同時には使えません。")
            require(not sys.stdin.isatty(), "レビューの使用量を標準入力から渡してください。")
            args.reading = meter.read(args.collect, sys.stdin.buffer)

        def invoke():
            result = _dispatch(args)
            if args.command in usage.MATERIALS:
                usage.material(run, result)
            return result

        return budget.guard(run, args, invoke)
    return _dispatch(args)


def _dispatch(args):
    c = args.command
    if c == "doctor":
        return doctor()
    if c == "verify":
        return verify()
    if c == "format":
        return bundle.format_text(load(run_dir(args.review) / "input/plan.json") if args.review else None)
    if c == "improvements":
        return improvements.report(args.review, args.repo, args.json)
    if c == "sessions":
        return (
            "\n".join(
                f"{run.name}　{m['created']}　{m.get('project', 'demo')}　{m['title']}"
                for run, m in prepare.all_runs()
                if not args.repo or args.repo in (m.get("project"), slug(m.get("project", "")))
            )
            or "保存済みのレビューはありません。"
        )
    if c == "start":
        if args.brief or args.focus:
            require(1000 <= args.budget <= 24000, "--budget は1000〜24000で指定してください。")
        run, reused = prepare.start(args)
        if not reused:
            with lock(run / "review/.budget.lock"):
                usage.begin(run)
        if args.brief and not (run/"done.json").exists():
            plan = load(run/"input/plan.json")
            if sequence.ordered(plan):
                with lock(run/"review/.budget.lock"), lock(run/"review/.lock"):
                    result = sequence.present(run, plan, budget=args.budget, resume=reused)
                    usage.material(run, result)
                return run.name + "\n" + result
        if not reused and (args.focus or args.brief):
            result = (focus.render(run, None, 1, args.budget) if args.focus
                      else bundle.brief(run, budget=args.budget))
            with lock(run / "review/.budget.lock"):
                usage.material(run, result)
            return run.name + "\n" + result
        return ("同じ版のレビューを再開します。\n" if reused else "") + ui.status(run)
    if c == "demo":
        return ui.status(prepare.demo())
    run = run_dir(args.run)
    if c == "libraries":
        from . import libraries
        data = libraries.collect(run, project_folder(args.repo))
        return json_text(data).rstrip() if args.json else libraries.format_report(data)
    if c in ("brief", "focus", "context", "submit", "resume"):
        plan = load(run / "input/plan.json")
        ordered = sequence.ordered(plan)
    if c == "brief":
        if ordered:
            with lock(run / "review/.lock"):
                return sequence.present(run, plan, args.page, args.budget)
        return bundle.brief(run, args.page, args.budget)
    if c == "focus":
        require(not ordered, "順送り中です。brief ID で現在の項目を取得してください。")
        return focus.render(run, args.part, args.page, args.budget)
    if c == "related":
        return bundle.related_page(run, args.part, args.index, args.page, args.budget)
    if c == "batch":
        return bundle.batch_page(
            run,
            request=intake.read_json() if args.reuse is None else None,
            reuse=args.reuse,
            number=args.page,
            budget=args.budget,
        )
    if c == "graph":
        from . import graph
        report = graph.verify(run)
        return json_text(report).rstrip() if args.json else "\n".join(["解析資料と問いが一致しました。", *graph.describe(report)])
    if c == "context":
        if ordered and not (run/"done.json").exists():
            if args.topic in ("questions", "extract"):
                raise Problem("順送り中です。brief ID で現在の項目を取得してください。")
            if re.fullmatch("Q[1-9][0-9]*", args.topic):
                from . import whole
                wanted = whole.question_id(plan, args.topic)
                with lock(run / "review/.lock"):
                    work = lines(run / "work.jsonl")
                    current = sequence.pending(plan, work, run=run)
                    require(wanted == current or any(row.get("step", {}).get("id") == wanted for row in work),
                            "先の問いはまだ提示されていません。brief ID で続行してください。")
            card = args.topic
            if re.fullmatch("Lib[1-9][0-9]*", card):
                card = next((c["id"] for c in plan["extraction"]["cards"]
                             if any(l["id"] == args.topic for l in c.get("libraries", []))), "")
                require(card, "この外部実装の番号はありません。")
            if re.fullmatch("E[1-9][0-9]*", card):
                with lock(run / "review/.lock"):
                    records = lines(run / "work.jsonl")
                    step = sequence.pending(plan, records, run=run)
                    require(card == step or any(card in r.get("reviews",{}) for r in records),
                            "先のカードはまだ提示されていません。brief ID で続行してください。")
        return prepare.context(run, args.topic, args.page)
    if c == "compare-dry":
        from .dry import preview
        return usage.plan(run, c, lambda spec: preview(run, args.pair, spec))
    if c == "read":
        return "\n\n".join(f"{r}\n{prepare.read_range(run, r)}" for r in args.refs)
    with lock(run / "review/.lock"):
        if (run / "done.json").exists() and c not in ("list", "resume", "preview", "status", "choose"):
            intake.verify_receipt(run)
        if c == "preview":
            from .preview import run_preview
            return run_preview(run, args)
        if c == "ui-preview":
            from .screen import preview
            from . import jest_policy

            def check_ui(spec):
                jest_policy.preview(run, spec, args.item, args.jest_repo)
                return preview(run, spec, args.full)

            return usage.plan(run, c, check_ui)
        if c == "history":
            return history(run, args.item, args.repo)
        if c == "status":
            return ui.status(run)
        if c == "submit":
            payload = intake.read_json()
            if args.finish:
                if ordered and not (run/"done.json").exists():
                    require(intake.current(run).get("stepPending") == sequence.schedule(plan)[-1],
                            "途中の提出に --finish は使えません。今回の1件を submit ID に渡してください。")
                return intake.submit_and_finish(run, payload) + "\n" + ui.status(run)
            result, bad = intake.submit(run, payload, part=args.part)
            if bad:
                raise Problem("\n".join([result, *bad]))
            if ordered:
                next_item = sequence.present(run, plan, resume=True)
                usage.material(run, next_item)
                return result + "\n" + next_item
            return result if args.part else result + "\n" + ui.status(run)
        if c == "finish":
            intake.finish(run)
            return ui.status(run)
        if c == "tests":
            from . import test_targets
            return test_targets.render(run, validated_board(run), args.item)
        if c == "evidence":
            return evidence.report(run, validated_board(run), args.item)
        if c == "probe":
            b = validated_board(run)
            if args.replay:
                return evidence.record(run, b, args.item, replay=True, jest_repo=args.jest_repo)
            return usage.plan(
                run, c, lambda spec: evidence.record(run, b, args.item, spec, jest_repo=args.jest_repo),
                item=b["X"].get(args.item),
            )
        if c == "reopen":
            require(args.reason.strip(), "理由を指定してください。")
            return evidence.record(run, validated_board(run), args.item, reopen=args.reason)
        if c == "defer":
            require(args.reason.strip(), "理由を指定してください。")
            return evidence.record(run, validated_board(run), args.item, defer=args.reason)
        if c == "amend":
            return intake.amend(run, args.item, args.reason, intake.read_json())
        if c in ("list", "resume"):
            if c == "resume" and not args.json and not (run / "done.json").exists():
                if ordered:
                    next_item = sequence.present(run, plan, resume=True)
                    usage.material(run, next_item)
                    return next_item
                return ui.status(run)
            data = results.build(run)
            args.missing = data["missing"]
            return json_text(data).rstrip() if args.json else results.render(data)
        if c == "intro":
            return board.intro(validated_board(run))
        if c == "choose":
            return ui.choose_item(run, args.target, args.action, args.words)
        if c == "next":
            return ui.present(run, args.item)
        if c == "more":
            return ui.present(run, args.item, more=True)
        if c == "compare":
            return ui.compare(run, args.item)
        if c == "inspect":
            return ui.inspect(run, args.item)
        if c == "later":
            return ui.later(run, args.view, args.note)
        if c == "answer":
            return ui.active(run, args.action, args.target, args.words)
        if c in ("change", "void"):
            # No accidental bulk overwrite via the shared question ID.
            require(
                args.target in ui.decisions(validated_board(run)),
                "変更・取消は回答済みの指摘IDを1件指定してください。",
            )
            return ui.active(run, c, args.target, args.words, getattr(args, "action", None))
        if c == "split":
            board.split_(store_dir(run), code_root(run), args.view, args.ids)
            return ui.status(run)
        if c == "mark":
            board.mark(store_dir(run), args.view, args.what, args.note)
            return "記録しました。"
        if c == "stats":
            return json_text(ui.stats(run)).rstrip()
        if c == "selected":
            return json_text(ui.selected(run)).rstrip()
        if c == "draft":
            return ui.put_draft(run, args.item, sys.stdin.read(3001))
        if c == "drafts":
            return ui.drafts(run)
        raise Problem("コマンドが見つかりません。")


def main():
    os.umask(0o077)
    args = parser().parse_args()
    try:
        require(not RUNS.is_relative_to(ROOT.parent), "保存先にはスキルの外のディレクトリを指定してください。")
        print(dispatch(args))
        if getattr(args, "missing", []):
            print("処理結果なし（検証前）　" + "、".join(args.missing), file=sys.stderr)
            return 2
        return 0
    except (
        Problem,
        AssertionError,
        ValueError,
        FileNotFoundError,
        PermissionError,
        KeyError,
        TypeError,
        OSError,
    ) as e:
        print("処理を止めました。" + str(e), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("中断しました。sessions で再開できます。", file=sys.stderr)
        return 130
