"""Group newly repeated syntax. Only locations, not review conclusions, come from this pass."""

import json

from .core import ENGINE, Problem, node_env, require, run_child


def analyze(root, changes, plan):
    from .axes import SOURCE

    if not any(c["file"].lower().endswith(SOURCE) and any(r["side"] == "repo" for r in c["ranges"])
               for c in changes):
        return
    try:
        scan = json.loads(run_child(
            ["node", ENGINE / "parts/dry-shapes.cjs", root.resolve()],
            cwd=ENGINE, env=node_env(), data=json.dumps(changes, ensure_ascii=False).encode(),
        ))
        errors = scan["errors"]
        if errors:
            # A missing baseline can turn existing repetitions into false additions.
            paths = "、".join(f"{e['side']}/{e['file']}" for e in errors[:3])
            plan["warnings"].append(f"DRYの構文比較で解析できないファイルが{len(errors)}件あります。"
                                    f"変更前後の件数は収録・解析できた範囲です。{paths}")
        plan["impact"]["dryShapes"] = scan["table"]
        plan["impact"]["dryScan"] = dict(counts=scan["counts"], errors=errors)
    except (Problem, ValueError, KeyError, TypeError, OSError):
        plan["warnings"].append("DRYの構文比較が未完了です。変更に関係する重複を手動で確認してください。")


LABELS = {"type": "型", "expression": "式", "function body": "関数本体", "block": "ブロック",
          "function": "関数", "data": "データ構造", "statement": "文", "jsx": "JSX"}


def _priority(group):
    if group["class"] == "test":
        return 3
    if group["class"] == "mixed":
        return 2
    return int(group["prior"] >= 2)


def _ref(site, *, column=False):
    span = str(site["line"])
    if site["last"] != site["line"]:
        span += "-" + str(site["last"])
    suffix = f"（{site['column']}列）" if column and "column" in site else ""
    return f"repo/{site['file']}:{span}{suffix}"


def _header(group):
    kind = LABELS.get(group["kind"], "構文")
    label = ("初めて重複", "既存の重複が増加", "実装とテスト等", "テスト等")[_priority(group)]
    return f"Z{group['id']} {kind}・{label} {group['prior']}→{len(group['sites'])}か所"


def _snippet(site, group):
    return " ".join((site.get("snippet") or group["example"]).split())


def card_lines(groups, file):
    """Give every group a concrete peer. Keep the complete site list in the graph."""
    lines = []
    for group in sorted(groups, key=lambda g: (_priority(g), g["id"])):
        sites = group["sites"]
        left = next((s for s in sites if s["file"] == file and s["touched"]), None)
        require(left and len(sites) > 1 and 0 <= group["prior"] < len(sites),
                "DRYの比較元・相手・変更前の件数が一致しません。")
        # Prefer a declaration or its expanded use, then a different file.
        right = min((s for s in sites if s is not left),
                    key=lambda s: (s["def"] == left["def"], s["file"] == file, s["touched"],
                                   s["file"], s["line"], s.get("column", 1)))
        header = _header(group)
        same_line = left["file"] == right["file"] and left["line"] == right["line"]
        if _priority(group) == 0 or same_line:
            lines.append(f"{header}　変更 {_ref(left, column=same_line)}　{_snippet(left, group)}")
            lines.append(f"  比較 {_ref(right, column=same_line)}　{_snippet(right, group)}")
        else:
            lines.append(f"{header}　+{left['line']} ↔ {_ref(right)}　{group['example'][:64]}")
    return lines


def details(impact):
    if "dryShapes" in impact:
        yield f"DRYの構文比較（Z番号）　{len(impact['dryShapes'])}組"
    for group in impact.get("dryShapes", []):
        yield _header(group) + "　" + group["example"]
        for s in group["sites"]:
            yield f"  {'変更' if s['touched'] else '既存'} {_ref(s, column=True)}　{_snippet(s, group)}"
    for e in impact.get("dryScan", {}).get("errors", []):
        yield f"DRYの構文比較で未解析　{e['side']}/{e['file']}"
