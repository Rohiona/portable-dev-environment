"""Bind a return-use finding to the JSX input and operation in the frozen tree."""

import json

from . import evidence as ev
from .core import ENGINE, Problem, node_env, run_child


def _candidates(plan, questions):
    """Derive the operations from the frozen comparison, independent of cited lines."""
    index = {s["id"]: s for s in plan.get("slices", [])}
    for q in questions:
        if q.get("category") != "return-use":
            continue
        for site in q.get("trace", []):
            row = index.get(site.get("sliceId"))
            if not row or row["ref"] != site["ref"]:
                continue
            file, number = row["ref"].rsplit(":", 1)
            path = file.removeprefix("repo/")
            if not path.endswith((".tsx", ".jsx")):
                continue
            origins = [dict(kind=x["kind"], line=int(x["ref"].rsplit(":", 1)[1]))
                       for x in row["inputs"] if x["ref"].rsplit(":", 1)[0] == file]
            if not any(x["kind"] == "JSX の呼び出し元" for x in origins):
                continue
            # Pin a shared call site, not just an operation with the same spelling.
            calls = {}
            for route in row["routes"]:
                calls[route["value"]] = {
                    (end["ref"], end["label"]) for end in route["ends"]
                    if end["kind"] == "呼出候補" and end["ref"].rsplit(":", 1)[0] == file
                }
            for left, right in q.get("pairs", []):
                for ref, op in calls.get(left, set()) & calls.get(right, set()):
                    sink = int(ref.rsplit(":", 1)[1])
                    yield dict(file=path, slice=row["id"], decision=int(number),
                               sink=sink, op=op, origins=origins, scope=site.get("scope"))


def _related(case, spans):
    """Use evidence to distinguish consumers, not to select individual checks."""
    if not case["scope"]:
        # Older plans have only the file. Do not resolve ambiguity by guessing.
        return True
    scope = ev.REF.fullmatch(case["scope"])
    if not scope or scope[2] != case["file"]:
        return False
    start, end = int(scope[3]), int(scope[4] or scope[3])
    return any(
        (a <= end and start <= b) or any(a <= x["line"] <= b for x in case["origins"])
        for a, b in spans
    )


def resolve(run, info, tree, item):
    """Return None outside the supported pattern, or a route or explicit gap."""
    if not item.get("id") or "plan.json" not in info.get("artifacts", {}):
        return None
    plan = ev.artifact(run, info, "plan.json")
    if plan.get("extraction", {}).get("coverage", {}).get("slices"):
        from .graph import expand
        plan = expand(run)
    if not plan.get("slices"):
        return None
    questions = ev.linked_questions(run, plan, item)
    if not questions:
        return None
    refs = {}
    for ref in item["body"]["refs"]:
        file, start, end = ev.cite(run, info, tree, ref)
        refs.setdefault(file, []).append((start, end))
    candidates = [c for c in _candidates(plan, questions) if c["file"] in refs]
    if not candidates:
        return None
    cases = {(c["slice"], c["sink"], c["op"]): c for c in candidates if _related(c, refs[c["file"]])}
    if not cases:
        return {"gap": "根拠行を値の利用先に対応づけられません。対象の部品と入力元を確認してください。"}
    if len(cases) != 1:
        return {"gap": "検証対象の呼び出しが複数あります。値の利用先と各呼び出しの関係を確認してください。"}
    spec = next(iter(cases.values()))
    path = spec["file"]
    text = ev.source(run / "input/repo", tree["repo"], path)
    try:
        raw = run_child(
            ["node", "--max-old-space-size=256", str(ENGINE / "parts/entry-slice.cjs")],
            cwd=ENGINE, env=node_env(), seconds=8,
            data=json.dumps(dict(text=text, file=path, spec=spec), ensure_ascii=False).encode(),
        )
        route = json.loads(raw)
    except (Problem, OSError, ValueError):
        return {"gap": "検証の入口を解析できません。Node.js と解析対象を確認してください。"}
    if not route:
        return {"gap": f"{spec['slice']} の JSX の入口を一つに特定できません。呼び出し元と入力の対応を確認してください。"}
    return dict(route, file=path, slice=spec["slice"], op=spec["op"])


def hint(route):
    if "gap" in route:
        return "入口未確認　" + route["gap"]
    kind = "条件が偽のときの入力" if route["conditional"] else "入力"
    return (
        f"検証の入口 {route['slice']}　{route['file']} の {route['entry']}（export {route['exportedAs']}）"
        f"から実行。{route['inner']} の直接実行では不足します。\n"
        f"  {route['read']}行 {kind} {route['input']} → {route['forward']}行 {route['attr']} → "
        f"{route['decision']}行 判定 → {route['sink']}行 {route['op']} 呼び出し"
    )


def check(route, coverage):
    """Only the focused run counts. A declaration can execute without invoking the function."""
    # A second callback on the same line cannot stand in for the entry.
    functions = [k for k, f in coverage.get("fnMap", {}).items()
                 if f["loc"]["start"]["line"] in (route["entryStart"], route["entryBody"])]
    invoked = len(functions) == 1 and coverage["f"].get(functions[0], 0) > 0
    hits = {s["start"]["line"] for k, s in coverage.get("statementMap", {}).items()
            if coverage["s"].get(k, 0) > 0}
    checks = {"入口の関数": invoked, "入力の取得": route["read"] in hits,
              "値の判定": route["decision"] in hits, "処理の呼び出し": route["sink"] in hits}
    route["checks"] = checks
    route["missing"] = [k for k, hit in checks.items() if not hit]
    return not route["missing"]
