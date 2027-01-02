"""Local follow-up queue projected from the latest evidence for each finding.

Use the same append-only ledger as verification. Rechecks, deferrals and
amendments must never leave a second, stale copy of the active task.
"""
from collections import Counter

from . import evidence
from .core import json_text, load, lock, require, run_dir, validated_board
from .intake import FINDS
from .prepare import all_runs
from .projects import slug

# The reported harm determines triage order only. It is not a verdict.
PRIORITY_HARMS = {"データが消える・おかしくなる", "使えない・止まる", "権限・情報漏れ"}
LEVELS = ("重大な影響の可能性", "重大性不明", "要調査")


def snapshot(item, row):
    """Attach enough context for a later investigation, without copying the proof."""
    body = item["body"]
    harm = body.get("harm") or "分からない"
    if harm in PRIORITY_HARMS:
        priority = LEVELS[0]
    elif harm == "分からない":
        priority = LEVELS[1]
    else:
        priority = LEVELS[2]
    plan = row["plan"]
    reason = row["reason"]
    if row["event"] == "defer":
        stage, todo = "本人が保留", "保留の理由と前回の検証条件を確認する"
    elif row["event"] == "reopen":
        stage, todo = "再調査", "再調査の理由に合わせて入力と対照を見直す"
    elif row.get("proof", {}).get("mockGuard", {}).get("blocked"):
        from .mock_guard import RETRY
        stage, todo = evidence.UNDECIDED, RETRY
    elif (route := row.get("proof", {}).get("entry")) and (route.get("gap") or route.get("missing")
            or (not route.get("checks") and reason.startswith(evidence.UNDECIDED))):
        from .entry_slice import hint
        stage, todo = evidence.UNDECIDED, hint(route).replace("\n  ", "　")
    elif "jest" in plan and row.get("proof", {}).get("jest", {}).get("red") and not plan.get("basis"):
        stage, todo = evidence.UNDECIDED, "失敗した条件の期待値を仕様書・契約・既存テストと照合する"
    elif reason.startswith(evidence.NOT_SEEN):
        stage, todo = evidence.NOT_SEEN, "発生条件、入力経路、観測のタイミングを照合する"
    elif reason.startswith(evidence.CONTRARY):
        stage, todo = evidence.CONTRARY, "主張と観測の差を確認し、必要なら候補を訂正する"
    elif reason.startswith(evidence.UNDECIDED):
        stage, todo = evidence.UNDECIDED, "期待値の出典、正常な対照、再実行の結果を確認する"
    else:
        stage, todo = evidence.HALTED, "停止した箇所と不足した依存や操作を調べ、再検証する"
    return dict(
        title=body.get("title") or body.get("premise") or item["id"],
        harm=harm, priority=priority, stage=stage,
        impact=body.get("brief") or body.get("trouble"),
        condition=body.get("when") or body.get("now"),
        refs=body.get("refs", []), setup=plan.get("setup") or todo,
    )


def tasks(run, board, records):
    if not records:
        return []
    rows = []
    for key, rec in records.items():
        item = board["X"][key]
        if rec["state"] != evidence.UNKNOWN or item["kind"] not in FINDS:
            continue
        # Old sessions carry the same facts in their finding and probe records.
        task = rec.get("improvement") or snapshot(item, rec)
        rows.append(dict(task, run=run.name, item=key, sha=rec["sha"], head=rec["head"],
                         base=rec["base"], verification=rec["id"], checked_at=rec["at"],
                         tool_version=rec["tool_version"], reason=rec["reason"]))
    return sorted(rows, key=lambda x: LEVELS.index(x["priority"]))


def notice(run, rows):
    """Keep unverified material outside of the numbered question and its answer."""
    if not rows:
        return ""
    urgent = sum(x["priority"] == LEVELS[0] for x in rows)
    unknown = sum(x["priority"] == LEVELS[1] for x in rows)
    out = [f"未確認の改善課題 {len(rows)}件（重大な影響の可能性 {urgent}件、重大性不明 {unknown}件）。"
           "回答・コメント案の対象外です。"]
    for x in rows[:3]:
        out.append(f"・{x['priority']}　{x['item']}　{x['title']}　［申告された影響　{x['harm']}］")
        out.append(f"　理由　{x['reason'][:240]}")
    if len(rows) > 3:
        out.append(f"ほか {len(rows)-3}件（うち優先確認 {max(0, urgent-3)}件）")
    out.append(f"根拠と再検証の準備　pr-review improvements {run.name}")
    return "\n".join(out)


def report(review, repo, as_json):
    require(bool(review) != bool(repo), "レビューID または --repo 名前 の一方を指定してください。")
    if review:
        run = run_dir(review)
        selected = [(run, load(run / "source.json"))]
    else:
        selected = [(run_dir(r.name), info) for r, info in all_runs()
                    if repo in (info.get("project"), slug(info.get("project", "")))]
    issues = []
    for run, info in selected:
        if not (run / "verification.jsonl").is_file() or not evidence.policy(run):
            continue
        with lock(run / "review/.lock"):
            board = validated_board(run)
            for task in tasks(run, board, evidence.history(run, board)):
                issues.append(dict(task, project=info.get("project"), number=info.get("number")))
    issues.sort(key=lambda x: LEVELS.index(x["priority"]))
    counts = dict(Counter(x["stage"] for x in issues))
    if as_json:
        return json_text(dict(count=len(issues), by_stage=counts, issues=issues)).rstrip()
    out = [f"未確認の改善課題 {len(issues)}件（保存済み {len(selected)}回を対象）"]
    if counts:
        out.append("　".join(f"{stage} {qty}件" for stage, qty in counts.items()))
    for x in issues:
        run_id, item = x["run"], x["item"]
        reason = x["reason"].removesuffix("　次に必要な準備　" + x["setup"])
        out.extend([
            "",
            f"【{x['priority']}・{x['stage']}】{x['title']}",
            f"対象　{run_id}　{item}　{str(x['head'])[:10]}　検証時 v{x['tool_version']}",
            f"申告された影響（未確認）　{x['harm']}　{x['impact'] or '不明'}",
            f"条件　{x['condition'] or '不明'}",
            "根拠　" + ("、".join(x["refs"]) or "不明"),
            "理由　" + reason,
            "次の準備　" + x["setup"],
            f"履歴　pr-review evidence {run_id} {item}",
        ])
    return "\n".join(out)
