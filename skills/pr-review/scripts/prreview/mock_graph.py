"""Project the attested implementation path out of a frozen whole-source graph."""

from bisect import bisect_left
from collections import defaultdict, deque
import json

from . import graph
from .core import require
from .graph_store import execute

_MAX_EDGES = 65_536
_MAX_STEPS = 250_000
_MAX_LINKS = 512
_LIMIT = "検証の経路が探索上限を超えました。検証対象または補助ファイルを絞ってください。"
# Exclude type-only references and module links. Importing two helpers does not
# imply that a particular invocation can observe both.
_VALUE_DECLS = {"VariableDeclaration", "BindingElement", "PropertyDeclaration",
                "PropertyAssignment", "FunctionDeclaration", "MethodDeclaration"}


def slice_for(run, info, target, spans, files):
    """No graph on older reviews. Missing or changed data on a graph review is an error."""
    if "plan.json" not in info.get("artifacts", {}):
        require(not info.get("graph_sha256"), "検証用の解析記録がありません。")
        return None
    from .evidence import artifact
    plan = artifact(run, info, "plan.json")
    if plan.get("graph", {}).get("schema", 0) < 8:
        return None
    graph.check_plan(run, plan)
    return graph._invoke(run / "input", verification=dict(
        target=target, spans=list(spans), files=sorted(set(files) | {target})))


def _merge(intervals):
    out = []
    for lo, hi in sorted(intervals):
        if out and lo <= out[-1][1] + 1:
            out[-1][1] = max(hi, out[-1][1])
        else:
            out.append([lo, hi])
    return out


def collect(conn, target, spans, files):
    """Follow only forward semantic edges in the tested revision. No arbitrary Cypher."""
    scopes = execute(conn, "MATCH (s:V) WHERE s.rev='repo' AND s.kind='whole_scope' RETURN s.detail")
    require(len(scopes) == 1, "全体グラフの解析範囲を確認できません。")
    stats = json.loads(scopes[0][0])["stats"]
    if not stats:
        # Graph projections without a snapshot have no source index.
        return None
    rows = execute(conn, """
        MATCH (a:Ast)-[e:Arc]->(b:Ast)
        WHERE a.rev='repo' AND a.file IN $files AND b.rev='repo'
          AND e.rel IN ['TREE','DEFINES','REF','CALLS','RENDERS','HANDLES']
        RETURN a.file,a.lo,e.rel,b.file,b.lo,b.hi,b.kind LIMIT 65537
    """, files=files)
    require(len(rows) <= _MAX_EDGES, _LIMIT)
    owners, outgoing, ends = [], defaultdict(list), {}
    for path, line, rel, dest, lo, hi, kind in rows:
        if rel == "TREE":
            ends[path] = hi
        elif rel == "DEFINES":
            if path == target:
                owners.append((lo, hi))
        elif rel != "REF" or kind in _VALUE_DECLS:
            outgoing[path].append((line, rel, dest, lo, hi))
    require(target in ends and spans, "全体グラフから検証対象の処理を特定できません。")
    for rows in outgoing.values():
        rows.sort()

    pending, reached, links = deque(), set(), set()
    for lo, hi in spans:
        require(1 <= lo <= hi and lo <= ends[target], "検証対象の根拠行が構文木と一致しません。")
        # Without an owner (e.g. a module constant), start with the given
        # expression lines. Never treat the source file as a single function.
        left, right = min(((a, b) for a, b in owners if a <= lo and hi <= b),
                          key=lambda p: p[1] - p[0], default=(lo, min(hi, ends[target])))
        pending.append((target, left, right))

    steps = 0
    while pending:
        path, start, stop = pending.popleft()
        if (path, start, stop) in reached:
            continue
        reached.add((path, start, stop))
        rows = outgoing[path]
        for i in range(bisect_left(rows, (start,)), len(rows)):
            line, rel, dest, lo, hi = rows[i]
            if line > stop:
                break
            steps += 1
            require(steps <= _MAX_STEPS, _LIMIT)
            if dest == path and ((start <= lo and hi <= stop) or
                                 (rel == "REF" and lo <= start and stop <= hi)):
                # An enclosing declaration may span the entire component.
                continue
            links.add((path, line, rel, dest, lo))
            require(len(links) <= _MAX_LINKS, _LIMIT)
            # Record an omitted dependency, but never load unrequested files.
            if dest in ends:
                pending.append((dest, lo, hi))
    by_file = defaultdict(list)
    for path, lo, hi in sorted(reached):
        by_file[path].append((lo, hi))
    require(not by_file.keys() & set(stats["repo"]["diagnostics"]),
            "検証経路に構文解析が未完了のファイルがあります。")
    return dict(ranges={k: _merge(v) for k, v in by_file.items()},
                links=[{"from": p, "line": n, "rel": r, "to": dst, "at": lo}
                       for p, n, r, dst, lo in sorted(links)])
