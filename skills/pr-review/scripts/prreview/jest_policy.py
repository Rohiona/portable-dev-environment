"""Choose the verifier from the frozen target and observed environment, not model claims."""
import os
from pathlib import PurePosixPath

from . import evidence as ev, jest_runner, react_locks, snapshot
from .core import Problem, load, require, validated_board

FIRST = ("先に tests で関連テストと入口を確認し、regression の手順で Jest を実行してください。"
         "環境を使えないことを機械が確認した場合だけ QuickJS に切り替えられます。")


def inventory(run, info):
    if "inventory.json" not in info.get("artifacts", {}):
        return None
    repo = ev.artifact(run, info, "inventory.json")["repo"]
    require(repo["commit"] == info["head"], "検証対象と依存の記録が一致しません。")
    return repo


def unsupported(repo, target):
    """A missing/unsupported lock, or an npm lock known not to contain Jest.

    An unreadable or older npm snapshot cannot prove absence. It must go
    through the same live, pinned dependency check as a Jest project.
    """
    if repo is None:
        return "旧形式のため依存の収録情報なし"
    for parent in PurePosixPath(target).parents:
        locks = [str(parent / name) for name in react_locks.LOCKS
                 if str(parent / name) in repo["dependencies"]]
        if not locks:
            continue
        if len(locks) != 1 or PurePosixPath(locks[0]).name not in react_locks.NPM:
            return "対応する npm ロックが一つに決まらないため"
        if repo.get("jest", {}).get(locks[0]) is False:
            return "対象の npm ロック直下に Jest がないため"
        return None
    return "対象を管理する npm ロックがないため"


def fixed_failure(repo, head, target):
    """Check the built-in requirements independently; never probe model-supplied extras."""
    if not repo:
        return None
    try:
        folder = snapshot.project_folder(repo)
        top = snapshot.git(folder, "rev-parse", "--show-toplevel").rstrip(b"\n")
        if top != os.fsencode(folder) or snapshot.rev(folder, head) != head:
            return None
    except (Problem, OSError, ValueError):
        return None
    modules = ["react", "react-dom/client", "jsdom"] if target.endswith((".jsx", ".tsx")) else []
    try:
        jest_runner.environment(str(folder), head, target, modules)
    except Problem as err:
        return str(err)[:180]
    except (ValueError, TypeError, KeyError, OSError):
        return "固定した実行環境の版または配置を確認できません。"
    return None


def allow(run, info, target, previous, trusted):
    """Permit a fallback only for this target and the current finding revision.

    Callers obtain previous through evidence.history, which also checks the
    sealed verification ids. A repeated QuickJS observation must recheck too.
    """
    require(isinstance(target, str) and snapshot.allowed(target) and target.endswith(ev.TYPES),
            "検証対象の JS・TS ファイルを確認してください。")
    if reason := unsupported(inventory(run, info), target):
        return dict(target=target, reason=reason, source="snapshot")
    require(previous and previous["event"] == "probe" and trusted, FIRST)
    case = previous["proof"].get("jest", {})
    prior = previous["proof"].get("fallback", {})
    if (case.get("unavailable") and previous["state"] == ev.UNKNOWN
            and previous["plan"]["jest"]["target"] == target):
        attempt = previous["id"]
    elif prior.get("attempt") and prior.get("target") == target:
        attempt = prior["attempt"]
    else:
        raise Problem(FIRST)
    reason = fixed_failure(trusted, info["head"], target)
    require(reason, "現在は固定依存の不足を確認できません。" + FIRST)
    return dict(target=target, reason=reason, source="environment", attempt=attempt)


def preview(run, spec, key, trusted):
    """The exploratory renderer is subject to the same gate as a final probe."""
    ui = spec.get("ui")
    require(isinstance(ui, dict), "画面の入口を確認してください。")
    target = ui.get("entry")
    info = load(run / "source.json")
    previous = None
    if key:
        from . import entry_slice
        require((run / "done.json").is_file() and ev.policy(run), "先に提出を確定してください。")
        board = validated_board(run)
        item = board["X"].get(key)
        require(item and item["kind"] in ev.FINDS, "指摘 ID を確認してください。")
        require(any(ev.REF.fullmatch(ref)[2] == target for ref in item["body"]["refs"]),
                "指摘の根拠と画面の入口が一致しません。")
        route = entry_slice.resolve(run, info, ev.artifact(run, info, "tree-id.json"), item)
        if route:
            require("gap" not in route and route["file"] == target
                    and route["exportedAs"] == ui.get("symbol", "default"), entry_slice.hint(route))
        previous = ev.history(run, board).get(key)
    return allow(run, info, target, previous, trusted)


def applicable(run, info, refs):
    """Return actual Jest scopes for a finding, excluding references to tests."""
    from .test_targets import TEST
    repo = inventory(run, info)
    targets = set()
    for ref in refs:
        match = ev.REF.fullmatch(ref)
        if match and match[2].endswith(ev.TYPES) and not TEST.search(match[2]):
            if not unsupported(repo, match[2]):
                targets.add(match[2])
    return targets


def blocked(run, info, item, previous):
    """A self-reported obstacle is not a substitute for a trusted first attempt."""
    targets = applicable(run, info, item["body"]["refs"])
    if not targets or item["body"].get("kind") != "指摘" or ev.linked_checks(run, info, item):
        return
    require(previous and previous["event"] == "probe" and previous["state"] == ev.UNKNOWN
            and (previous["proof"].get("tools") or previous["proof"].get("jest", {}).get("unavailable"))
            and previous["plan"].get("jest", {}).get("target") in targets, FIRST)
