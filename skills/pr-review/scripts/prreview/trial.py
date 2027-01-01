"""Preflight receipts and compatibility checks for isolated reviewer jobs."""

from contextlib import contextmanager

from . import __version__, preflight
from .core import ROOT, atomic, digest, load, lock, require

RECEIPT = "trial-check.json"


@contextmanager
def admission(run, provider):
    """Keep the single-launch lock from the freshness check through process creation."""
    require(not run.is_relative_to(ROOT.parent), "試験記録の保存先をスキルの外にしてください。")
    with lock(run / "review/.budget.lock"):
        with lock(run / "review/.lock"):
            info = load(run / "source.json")
            require(info.get("tool_version") == __version__ and not info.get("demo"),
                    "現行版の start --new で準備した回が必要です。")
            require(not any((run / name).exists() for name in
                            (RECEIPT, "attempts.jsonl", "work.jsonl", "done.json",
                             "review/chat/out.jsonl", "verification.jsonl", "budget.json")),
                    "開始済みの回です。再起動しません。")
            binary, check = preflight.check(provider)
            require(check["status"] == "current" and check["cli_version"] == check["latest_version"],
                    f"CLI {check['cli_version']} と公開版 {check['latest_version']} が異なるため停止しました。")
            check["source"] = digest((run / "source.json").read_bytes())
            check["alias"] = "sonnet" if provider == "claude" else "default"
            yield binary, check


def reserve(run, provider):
    """Record the preflight for an externally managed reviewer."""
    with admission(run, provider) as (binary, check):
        atomic(run / RECEIPT, check)
    return binary, check


def condition(run, record):
    """Use only the version observed in this run. Never substitute the host CLI."""
    path = run / RECEIPT
    if not path.exists():
        return {"status": "unchecked"}
    require(not path.is_symlink(), "事前確認の記録を確認してください。")
    check = load(path)
    require(check["provider"] == record["provider"] and
            check["source"] == digest((run / "source.json").read_bytes()),
            "事前確認と集計の対象が異なります。")
    status = "ok"
    if check["status"] != "current" or check["cli_version"] != check["latest_version"]:
        status = "not_current"
    elif not record["cli_version"] or check["cli_version"] != record["cli_version"]:
        status = "cli_mismatch"
    elif record["model_status"] != "ok" or not record["model"]:
        status = "model_unconfirmed"
    elif check["alias"] == "sonnet" and not record["model"].startswith("claude-sonnet-"):
        status = "family_mismatch"
    result = dict(status=status, **{key: check[key] for key in
                                    ("cli_version", "latest_version", "checked_at", "alias")})
    if "jest_trusted" in check:
        require(type(check["jest_trusted"]) is bool, "Jest の実行条件を確認してください。")
        result["jest_trusted"] = check["jest_trusted"]
    return result


def compare(runs):
    """Compare only matched setups within a provider on one frozen change."""
    from . import budget, usage

    require(len(runs) >= 2, "比較する回を2件以上指定してください。")
    seen, groups = set(), {}
    target = None
    for run in runs:
        with lock(run / "review/.budget.lock"), lock(run / "review/.lock"):
            info = load(run / "source.json")
            require((run / "done.json").is_file(), "未提出の回が含まれています。")
            current = (info["identity"], info["tool_version"], info["artifacts"])
            if target is None:
                target = current
            require(current == target, "対象版、資料または道具の版が異なります。")
            state = budget._read(run)
            require(not state["paused"] and not budget._waiting(state), "中断中の回が含まれています。")
            row = state.get("measurement")
            require(row and row.get("condition", {}).get("status") == "ok"
                    and row["condition"] == condition(run, row),
                    "実行前の確認がないか、実行環境が一致しない回があります。")
            require(row["job"] not in seen, "同じ実行を重複して指定できません。")
            seen.add(row["job"])
            summary = usage._verification(run)
            require(summary is not None and not summary["pending_count"],
                    "事実確認が終わっていない回があります。")
            identity = {k: row[k] for k in ("model", "cli_version", "effort")}
            identity["jest_trusted"] = row["condition"].get("jest_trusted", False)
            group = groups.setdefault(row["provider"], dict(environment=identity, runs=0))
            require(group["environment"] == identity,
                    "同じ提供元の回で、使用モデル、CLI の版、思考設定または Jest の実行条件が異なります。合算できません。")
            group["runs"] += 1
    return dict(compatible=True, groups=groups)
