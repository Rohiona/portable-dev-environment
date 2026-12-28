"""Compare statically reachable imports in the two saved trees."""

import json
from pathlib import Path

from .core import ENGINE, Problem, atomic, load, node_env, run_child

MISSING = "ビルドの記録なし（旧版など）。"
LABELS = {
    "new": "変更後のみ",
    "existing": "変更前から",
    "fixed": "変更前のみ",
    "unknown": "比較未確認",
}


def scan(input_root: Path, meta: dict) -> dict:
    changed = meta["changed"]
    result = dict(entries=[], issues=[], warnings=[])
    if any(
        f.endswith((".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".json"))
        for f in changed
    ):
        try:
            result = json.loads(
                run_child(
                    ["node", str(ENGINE / "parts/build-graph.cjs"), str(input_root.resolve())],
                    data=json.dumps(changed).encode(),
                    cwd=ENGINE,
                    env=node_env(),
                    seconds=25,
                )
            )
        except (Problem, OSError, ValueError):
            result["warnings"].append(
                "ビルドの静的解析に失敗。設定と利用側を個別に確認してください。"
            )
    result["entries"].sort(key=lambda e: (e["config"], e["entry"]))
    result["warnings"].sort()
    result["issues"].sort(
        key=lambda i: (
            i["status"] != "new",
            i["kind"] != "fixed-extension",
            i["file"],
            i["line"],
            i["config"],
            i["entry"],
        )
    )
    return result


def analyze(input_root: Path, meta: dict, *, tracked=None) -> dict:
    result = scan(input_root, meta)
    if tracked is not None:
        for issue in result["issues"]:
            if issue["kind"] != "fixed-extension":
                continue
            expected = issue["expected"]
            names = tracked[issue["side"]]
            issue["absent"] = expected not in names and not any(
                str(parent) in names for parent in Path(expected).parents
            )
            if not issue["absent"]:
                issue["status"] = "unknown"
                issue["reason"] = "指定先または親パスが収集対象外。Git 上の欠落は未確認"
    atomic(input_root / "builds.json", result)
    return result


def questions(data):
    """A new static discrepancy needs a response, including when its importer didn't change."""
    for n, issue in enumerate(data["issues"], 1):
        if issue["side"] != "repo" or issue["status"] != "new":
            continue
        config = f"repo/{issue['config']}:{issue['configLine']}"
        location = f"repo/{issue['file']}:{issue['line']}"
        yield dict(
            kind="ビルド",
            focus=True,
            title=f"B{n} ビルドの参照先に変更後だけの相違",
            fact=f"{config} → {location}　{issue['reason']}",
            ask=f"context ID builds の B{n} で、この経路が実際に使われるか、"
            "解決先の相違がビルドを妨げるかを確認してください。静的な差だけでは未確認です。",
            sites=[{"ref": config}, {"ref": location}],
        )


def _summary(data):
    counts = [i["status"] for i in data["issues"]]
    items = [f"関連する入口 {len(data['entries'])}件"]
    items.extend(f"{label} {counts.count(key)}件" for key, label in LABELS.items() if key in counts)
    if data["warnings"]:
        items.append(f"未確認 {len(data['warnings'])}件")
    return "ビルド（静的確認、実行なし）　" + "、".join(items) + "。"


def overview(input_root: Path) -> str:
    path = input_root / "builds.json"
    if not path.is_file():
        return MISSING
    data = load(path)
    text = _summary(data)
    new = [
        f"B{n} {i['file']}:{i['line']}"
        for n, i in enumerate(data["issues"], 1)
        if i["status"] == "new"
    ]
    if new:
        text += " " + "、".join(new[:3]) + "。"
    if any(data.values()):
        text += " 詳細は context ID builds で確認してください。"
    return text


def report(input_root: Path) -> str:
    path = input_root / "builds.json"
    if not path.is_file():
        return MISSING
    data = load(path)
    lines = [
        _summary(data),
        "保存した JS・TS の esbuild 形式と Next.js 標準の入口から import を比較。実際のビルドや設定は実行していません。",
        "生成物・外部依存・動的設定は未確認です。解決先の相違だけでは失敗と断定できません。",
    ]
    for item in data["entries"]:
        target = (
            f"Next.js 標準の入口候補 {item['routes']}件" if item.get("routes") else item["entry"]
        )
        lines.append(f"入口　{item['config']}:{item['configLine']} → {target}")
        for key, label in (("before", "変更前"), ("after", "変更後")):
            if item.get(key):
                lines.append(f"  {label}の変更箇所まで　" + " → ".join(item[key]))
    for n, issue in enumerate(data["issues"], 1):
        side = issue["side"] + "/"
        lines.append(
            f"B{n}　{LABELS[issue['status']]}　{side}{issue['file']}:{issue['line']} "
            f"「{issue['specifier']}」　{issue['reason']}"
        )
        if issue["chain"]:
            lines.append(
                f"  {side}{issue['config']}:{issue['configLine']} → " + " → ".join(issue["chain"])
            )
        if issue["expected"]:
            lines.append("  設定の指定先　" + issue["expected"])
        if issue["resolved"]:
            lines.append("  通常の解決候補　" + issue["resolved"])
        if issue["tsconfig"]:
            lines.append("  型設定　" + issue["tsconfig"])
        if previous := issue.get("previous"):
            target = previous["expected"] or previous["resolved"] or "解決先不明"
            lines.append(f"  変更前　before/{issue['file']}:{previous['line']} → {target}")
    lines.extend("未確認　" + note for note in data["warnings"])
    return "\n".join(lines)
