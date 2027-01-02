"""Rank tests to read, without treating a reference or a matching name as coverage."""

import json
from pathlib import PurePosixPath
import re

from . import entry_slice, evidence
from .core import ENGINE, Problem, load, node_env, require, run_child
from .snapshot import allowed

MAX_FILES = 4096
MAX_BYTES = 16 * 1024 * 1024
MAX_RESULTS = 16
TEST = re.compile(r"(?:^|/)__tests__/|(?:^|[./])(?:spec|test)\.[^.]+$")
CONFIG = re.compile(r"(?:^|/)(?:js|ts)config(?:\.[^/]*)?\.json$")


def _graph(root, index, targets, tests, scripts, warnings):
    files, configs, total = {}, {}, 0
    # Preserve the most promising candidates when a large tree exceeds a limit.
    configs_first = sorted(f for f in index if CONFIG.search(f) and allowed(f))
    paths = dict.fromkeys([*targets, *configs_first, *tests, *scripts])
    for path in paths:
        if len(files) + len(configs) >= MAX_FILES:
            break
        text = evidence.source(root, index, path)
        total += len(text.encode())
        if total > MAX_BYTES:
            break
        (configs if path.endswith(".json") else files)[path] = text
    if len(files) + len(configs) < len(paths):
        warnings.append("資料の解析上限に達したため、参照の追跡は一部です。")
    payload = dict(files=files, configs=configs, targets=targets, tests=[p for p in tests if p in files])
    try:
        raw = run_child(
            ["node", "--max-old-space-size=384", str(ENGINE / "test-targets.cjs")],
            cwd=ENGINE, env=node_env(), seconds=20, data=json.dumps(payload, ensure_ascii=False).encode(),
        )
        result = json.loads(raw)
    except (Problem, OSError, ValueError):
        warnings.append("参照の解析は未完了です。ファイル名と配置の候補のみ示します。")
        return []
    warnings.extend(result["gaps"])
    return result["matches"]


def _package(path, index):
    return next((p for p in path.parents if str(p / "package.json") in index), None)


def _neighbor(test, targets, index):
    """Only suggest neighboring examples within the same package."""
    path = PurePosixPath(test)
    folder = path.parent.parent if path.parent.name in ("__tests__", "test", "tests") else path.parent
    stem = re.sub(r"\.(?:test|spec)$", "", path.stem)
    same_package = targets.get(_package(path, index), [])
    if any(stem == p.stem and folder == p.parent for p in same_package):
        return 4, "対象と同じ場所・同じ名前"
    if stem != "index" and any(stem == p.stem for p in same_package):
        return 5, "対象と同じ名前"
    if any(p.parent == folder for p in same_package):
        return 6, "近くのテスト（書き方の参考）"
    return 7, ""


def discover(run, info, tree, item):
    index = tree["repo"]
    targets = []
    for ref in item["body"]["refs"]:
        path, _, _ = evidence.cite(run, info, tree, ref)
        if path.endswith(evidence.TYPES) and path not in targets:
            targets.append(path)
    warnings, rows = [], []
    if not targets:
        warnings.append("根拠に追跡できる JavaScript・TypeScript のファイルがありません。")
    else:
        scripts = sorted(p for p in index if p.endswith(evidence.TYPES)
                         and not p.endswith((".d.ts", ".d.mts", ".d.cts")) and allowed(p))
        paths = {}
        for path in map(PurePosixPath, targets):
            paths.setdefault(_package(path, index), []).append(path)
        ranked = {t: _neighbor(t, paths, index) for t in scripts if TEST.search(t)}
        tests = sorted(ranked, key=lambda p: (ranked[p][0], p))
        if tests:
            matches = _graph(run / "input/repo", index, targets, tests, scripts, warnings)
            for row in matches:
                t, depth = row["test"], row["depth"]
                reason = "直接参照" if depth == 1 else f"間接参照（{depth}段）"
                ranked[t] = (depth, f"{row['line']}行から{reason}　{row['target']}")
        for test in targets:
            if test in ranked:
                ranked[test] = (0, "指摘の根拠にあるテスト")
        rows = [dict(path=t, reason=why) for t, (_, why) in
                sorted(ranked.items(), key=lambda pair: (pair[1][0], pair[0])) if why]
        if len(rows) > MAX_RESULTS:
            warnings.append(f"候補は{len(rows)}件です。上位{MAX_RESULTS}件のみ表示します。")
    result = dict(targets=targets, tests=rows[:MAX_RESULTS], warnings=warnings)
    route = entry_slice.resolve(run, info, tree, item)
    if route:
        result["entry"] = route
    return result


def render(run, b, key):
    item = b["X"].get(key)
    require(item and item["kind"] in evidence.FINDS, "検証対象の指摘IDを確認してください。")
    info = load(run / "source.json")
    result = discover(run, info, evidence.artifact(run, info, "tree-id.json"), item)
    lines = [f"{key}　関連テスト候補　収録した変更後の JS・TS の参照を最大3段まで追跡",
             "対象　" + ("、".join(result["targets"]) or "なし")]
    if "entry" in result:
        lines.append(entry_slice.hint(result["entry"]))
    if "plan.json" in info.get("artifacts", {}):
        plan = evidence.artifact(run, info, "plan.json")
        refs = [row["title"] for c in plan.get("extraction", {}).get("cards", [])
                if c["file"] in result["targets"] for row in c.get("libraries", [])]
        if refs:
            lines.append("外部実装の確認先　context " + run.name + " Lib番号。"
                         "検証結果を決める依存は実物を使い、判別できない影響は未確認に残します。")
            lines.extend(refs)
    from . import jest_policy
    if jest_policy.applicable(run, info, item["body"]["refs"]):
        lines.append("動作は Jest 優先。既存ケースか追加ケースを指定し、固定依存が使えないと確認できた場合だけ QuickJS に切り替えます。")
    lines.extend(f"repo/{t['path']}　{t['reason']}" for t in result["tests"])
    if not result["tests"]:
        lines.append("候補を検出できませんでした。テストが存在しないとは限りません。")
    lines.extend(result["warnings"])
    lines.append("未実行です。実際の入力条件と期待値の検査があるかをテスト本文で確かめてください。")
    return "\n".join(lines)
