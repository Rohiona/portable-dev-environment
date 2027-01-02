"""Audit replacements against the frozen verification path. Never run a test here."""
import json
import re

from . import evidence as ev, mock_graph
from .core import ENGINE, Problem, digest, node_env, require, run_child

RETRY = "判定・状態の変化を実装と同じ依存で再検証し、模擬は外部入力と呼び出しの記録に限る"
_REASONS = {
    "target": "検証対象そのものを置き換えています",
    "state": "テスト側が観測する状態をモックが作っています",
    "instance": "生成したオブジェクトの動作をモックが代行しています",
    "return": "実装の戻り値をテスト用の値に置き換えています",
    "dependency": "検証経路で使う処理がモックに置き換わっています",
    "unknown": "モックと検証結果の独立性を確認できません",
}


def _stubs(spec):
    """QuickJS permits data, recording, and declarative effects, not user factories."""
    ui = spec.get("ui")
    watch = spec.get("observe") if ui else spec.get("watch")
    for name, defs in (ui or spec).get("mocks", {}).items():
        def leaves(entries, prefix=""):
            for label, value in entries.items():
                member = prefix + label
                if ui and "members" in value:
                    yield from leaves(value["members"], member + ".")
                    continue
                kind = value["kind"] if ui else next(iter(value))
                behavior = "input"
                if kind in ("request", "deferred", "path", "search"):
                    behavior = "environment"
                # Only the call is being measured, never a value fabricated by this stub.
                if isinstance(watch, dict) and watch["module"] == name and (
                        watch.get("name", watch.get("symbol")) == member):
                    behavior = "counter"
                yield dict(module=name, member=member, kind=kind, line=None, behavior=behavior)
        yield from leaves(defs)


def _request(run, info, tree, item, spec, proof):
    case = spec.get("jest")
    root = run / "input/repo"
    if case:
        from .regression import _files
        target, test = case["target"], case["test"]
        original = ev.source(root, tree["repo"], test) if test in tree["repo"] else ""
        text = original + ("\n" + case["code"] if "code" in case else "")
        require(proof["jest"]["sha256"] == digest(text.encode()), "検証したテストと解析対象が異なります。")
        data = dict(target=target, files=_files(run, tree, "repo", case), text=text,
                    test=test, aliases=case.get("aliases", {}))
    else:
        target = spec.get("ui", spec)["entry"]
        paths = list(proof["repo"]["sources"])
        data = dict(target=target, files=ev.read_modules(root, tree["repo"], paths),
                    mocks=list(_stubs(spec)))
    refs = [ev.REF.fullmatch(ref) for ref in item["body"]["refs"]]
    spans = [(int(m[3]), int(m[4] or m[3])) for m in refs if m and m[2] == target]
    for n in proof.get("jest", {}).get("lines", []):
        spans.append((n, n))
    route = proof.get("entry", {})
    if route.get("file") == target:
        spans.extend((route[k], route[k]) for k in ("read", "decision", "sink"))
    require(spans and target in data["files"], "検証の入口が不明です。")
    path = mock_graph.slice_for(run, info, target, sorted(set(spans)), list(data["files"]))
    if path:
        data.update(path)
    return data


def check(run, info, tree, item, spec, proof):
    report = proof["mockGuard"] = dict(blocked=True)
    try:
        data = _request(run, info, tree, item, spec, proof)
        raw = run_child(["node", "--max-old-space-size=384", str(ENGINE / "parts/mock-boundary.cjs")],
                        cwd=ENGINE, env=node_env(), seconds=12,
                        data=json.dumps(data, ensure_ascii=False).encode())
        audit = json.loads(raw)
        hazards = audit["hazards"]
        # Prefer an observed side effect or substitution at the cited site to
        # another stub in a helper. The full test is still in the original record.
        priority = ("target", "state", "instance", "return", "dependency", "unknown")
        hazards.sort(key=lambda h: priority.index(h["reason"]))
        report.update(count=audit["count"], graph="ranges" in data, links=len(data.get("links", [])),
                      hazards=hazards[:12], gaps=audit["gaps"][:5])
        if hazards:
            hit = hazards[0]
            name = " ".join(hit["module"].split())[:90]
            at = ""
            if hit["line"]:
                file = hit["origin"].rsplit("/", 1)[-1][:80]
                at = f"（{file} {hit['line']}行）"
            return f"{name}{at}　{_REASONS[hit['reason']]}。実物での再検証が必要です。"
        if audit["gaps"]:
            return "モックの影響を切り分けられません。" + audit["gaps"][0]
        report["blocked"] = False
    except (Problem, OSError, ValueError, TypeError, KeyError, AttributeError):
        return "モックの影響を照合できません。対象の版、解析グラフ、テストと実装の対応を確認してください。"


def applies(plan, proof):
    if "jest" in plan:
        return True
    # Even a QuickJS run without explicit stubs may load a checked-in test double.
    case = plan.get("ui", plan)
    return bool(case.get("mocks")) or any(
        re.search(r"(?:^|/)(?:__mocks__|__tests__)/|[.](?:mock|spec|test)[.][cm]?[jt]sx?$", path)
        for path in proof.get("repo", {}).get("sources", {})
    )


def legacy(run, info, item, row):
    """Project historical results without modifying receipts or re-running their code."""
    if row["state"] not in (ev.PASS, ev.CONDITIONAL, ev.REFUTED) or not applies(row["plan"], row["proof"]):
        return row
    proof = dict(row["proof"])
    if "mockGuard" in proof:
        require(proof["mockGuard"].get("blocked") is False, "モックを除外できない検証が成立扱いになっています。")
        return row
    if "tree-id.json" in info.get("artifacts", {}):
        tree = ev.artifact(run, info, "tree-id.json")
        reason = check(run, info, tree, item, row["plan"], proof)
    else:
        proof["mockGuard"] = dict(blocked=True)
        reason = "旧記録にモックを照合するための実装がありません。同じ版で再検証してください。"
    if reason:
        return dict(row, proof=proof, state=ev.UNKNOWN, reason=ev.UNDECIDED + "　" + reason)
    return dict(row, proof=proof)
