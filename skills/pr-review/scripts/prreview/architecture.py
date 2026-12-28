"""Compare the two collected trees with the user's registered architecture rules."""

import json
from pathlib import Path
import posixpath
import sys

from .core import ROOT, Problem, node_env, run_child

CHECK = ROOT.parents[1] / "architecture-check"
WORKER = Path(__file__).with_name("arch_worker.py")


def _target(issue, base):
    if issue["rule"] == "extension":
        spec = issue["key"][2].partition("?")[0].replace("\\", "/")
        return posixpath.normpath(posixpath.join(posixpath.dirname(issue["file"]), spec))
    if len(issue["key"]) > 2 and issue["rule"] in (
        "outside-source", "unknown-layer", "test-dependency", "group-boundary", "dependency",
    ):
        return posixpath.normpath(posixpath.join(base, issue["key"][2]))
    return None


def _omissions(data, tracked):
    # Filtered names may be private. Use them only in memory in the collector,
    # never in a worker payload, saved artifact or diagnostic.
    scope = data.pop("_scope")
    for side, label in (("before", "変更前"), ("repo", "変更後")):
        coverage = data["coverage"][side]
        if tracked is None:
            if coverage["excluded"]:
                data["warnings"].append(f"{label}の収集対象外に検査対象があるか未確認です。")
            continue
        omitted = set()
        filtered = tracked[side] - set(scope[side])
        # The resolver distinguishes assets from source by their existence.
        # A filtered asset must not become a new missing-extension finding.
        count = len(data["issues"])
        data["issues"] = [i for i in data["issues"] if _target(i, scope["base"]) not in filtered]
        if held := count - len(data["issues"]):
            data["warnings"].append(f"{label}の参照先が未収録のため {held} 件の判定を保留しました。")
        for path in filtered:
            if any(part in scope["ignored"] for part in path.split("/")):
                continue
            if any(path == p or path.startswith(p + "/") for p in scope["external"]):
                continue
            inside = any(path.startswith(p + "/") for p in data["sources"])
            if inside and path.endswith(tuple(scope["extensions"])) and not path.endswith(tuple(scope["skip"])):
                omitted.add(path)
            manifest = path.rsplit("/", 1)[-1] in (
                "tsconfig.json", "jsconfig.json", "package.json", "pnpm-workspace.yaml",
            )
            if scope["resolve"] and (path == scope["config"] or manifest):
                omitted.add(path)
        coverage["omitted"] = len(omitted)
        if omitted:
            data["warnings"].append(f"{label}の検査対象または依存解決の設定が {len(omitted)} 件未収録です。")
            # An omitted peer can hide an old finding. A missing module or
            # config can also change the resolution in an unchanged importer.
            data["issues"] = [
                i for i in data["issues"]
                if i["file"] not in omitted and i["rule"] not in scope["importRules"]
            ]
            if scope["resolve"]:
                data["warnings"].append("参照先の解決に影響するため、依存関係を使う規則の差分は保留しました。")
    if data["warnings"]:
        data["status"] = "partial"


def analyze(root, meta, *, project_root=None, tracked=None):
    """Return a local report without touching the working tree or any comparison settings."""
    result = dict(
        base=meta.get("base"), head=meta.get("head"), exceptions="not-applied",
        status="unavailable", warnings=[], issues=[], coverage={}, rules=[], sources=[], layers=0,
    )
    if not (CHECK / "scripts/check.py").is_file():
        result["warnings"].append("同梱の architecture-check が見つかりません。")
    elif project_root is None:
        result["warnings"].append("登録設定を特定する元のリポジトリがありません。")
    else:
        try:
            args = [sys.executable, "-I", "-B", str(WORKER), str(root.resolve()), str(project_root.resolve())]
            payload = {key: meta[key] for key in ("base", "head", "changed")}
            data = json.loads(run_child(
                args, cwd=ROOT, env=node_env(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0"),
                data=json.dumps(payload).encode(), seconds=90,
            ))
            if data["status"] == "checked":
                _omissions(data, tracked)
            result.update(data)
        except (Problem, OSError, ValueError, TypeError, KeyError):
            result.update(status="error", warnings=["アーキテクチャ検査を完了できませんでした。"])
    return result
