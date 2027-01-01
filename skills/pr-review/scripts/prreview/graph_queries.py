"""Read selected calls, evidence and review-index paths from a restored graph."""

from collections import Counter, defaultdict

from .core import require
from .graph_store import SIDES, execute, statement


def _counts(decisions, pairs):
    """Count overlapping declarations independently of the Cypher selection."""
    labels = defaultdict(set)
    for nid, row in decisions.items():
        for label in row["values"]:
            labels[label].add(nid)

    # A resolved call binding also establishes provenance where the two
    # declaration-level origin lists alone do not overlap.
    overlap = {tuple(sorted(pair)) for pair in pairs}
    common = overlap.copy()
    for nid, row in decisions.items():
        if not row["touched"]:
            continue
        peers = Counter(peer for label in row["values"] for peer in labels[label])
        origins = set(row["origins"])
        for other, shared in peers.items():
            if other == nid or shared < 2:
                continue
            pair = tuple(sorted((nid, other)))
            overlap.add(pair)
            if not origins.isdisjoint(decisions[other]["origins"]):
                common.add(pair)
    return dict(multi=len(decisions), changed=sum(row["touched"] for row in decisions.values()),
                traceable=sum(row["touched"] and row["traceable"] for row in decisions.values()),
                overlap=len(overlap), origin=len(common), flow=len(pairs))


def _question(matches, paths):
    """One question per ordered pair. Keep every hit and route in the link index."""
    def describe(point):
        return {k: v for k, v in point.items() if k not in ("root", "origins")}

    # Numeric scanner order is intentional: call/2 precedes call/10 here.
    ordered = sorted(matches, key=lambda item: int(item[0]["hit"][3].split("/")[1]))
    primary, source = ordered[0]
    outer, inner = describe(primary["outer"]), describe(primary["inner"])
    shared = [key for key in outer["values"] if key in inner["values"]]
    calls = sorted({link["hit"][3] for link, _ in ordered})
    labels = list(dict.fromkeys(link["hit"][2].split("/", 1)[1] for link, _ in ordered))
    require(set(labels) <= set(shared), "呼び出し側と受け取り側で選択肢が一致しません。")
    evidence = dict(consumer=outer, producer=inner, shared=shared, source=source,
                    projectedField=primary["call"]["fields"], transfer=primary["steps"], usedBy=labels,
                    affected=any(step["at"]["changed"] for step in primary["steps"]),
                    sameDefault=outer["default"] is not None and outer["default"] == inner["default"])
    evidence["relation"] = (f"{outer['test']} と {inner['test']} は同じ入力を判定し、"
                            f"{'、'.join(labels)} では呼び出し先の結果を呼び出し元で使う。")
    fallback = f"既定の結果（{outer['default']}）" if outer["default"] else "別の分岐"
    evidence["ask"] = (f"呼び出し先が新しい種類を扱うようになった場合、呼び出し元の{fallback}に流れて"
                       "結果が使われない可能性はあるか。両方で種類を列挙する理由はあるか。")
    return dict(groups=primary["groups"], paths=paths, branches=sorted(labels), calls=calls, evidence=evidence)


def _revision(conn, graph, hits, traces):
    vertices = graph.vertices
    decisions = {nid: data for nid, (kind, data) in vertices.items() if kind == "decision"}
    groups = defaultdict(list)
    sources = defaultdict(list)
    for src, rel, dst in graph.rels:
        if rel == "CONTAINS_DECISION":
            groups[dst].append(src.split("/", 1)[1])
        elif rel == "REVIEW_ORIGIN":
            sources[src].append(dst)

    paths = {}
    links = []
    pairs = defaultdict(list)
    for hit in hits:
        a, b, _, call = hit
        if a not in paths:
            paths[a] = sorted(execute(conn, statement("paths"), rev=graph.rev, outerId=a))
        matches = traces.get((graph.rev, *hit))
        require(matches, "グラフの検出結果に対応する呼び出し経路がありません。")
        for src, route in sorted(matches):
            require(len(route) >= 2 and route[-1] == call and route[0].startswith("arm/"),
                    "グラフの呼び出し経路が検出結果と一致しません。")
            require(len(sources[src]) == 1, "グラフの入力宣言を一意に特定できません。")
            link = dict(hit=hit, groups=[sorted(groups[a]), sorted(groups[b])], origin=vertices[src][1],
                        outer=decisions[a], inner=decisions[b], call=vertices[call][1],
                        route=list(route), steps=[vertices[step][1] for step in route[1:-1]])
            links.append(link)
            pairs[a, b].append((link, vertices[sources[src][0]][1]))

    questions = [_question(pairs[a, b], paths[a]) for a, b in sorted(pairs)]
    kinds = Counter(kind for kind, _ in vertices.values())
    active = sum(nid.startswith("comparison/R") for nid in vertices)
    inventory = dict(groupCount=kinds["group"], indexCount=kinds["index"], comparisons=active,
                     references=kinds["comparison"] - active, new=len(questions))
    return dict(counts=_counts(decisions, pairs), inventory=inventory, questions=questions,
                paths=sorted(path for rows in paths.values() for path in rows), hits=hits, links=links)


def collect(conn, graphs):
    """Only detect selects matches. Trace may include calls that did not qualify."""
    if not isinstance(graphs, dict):
        graphs = {graph.rev: graph for graph in graphs}
    hits = {side: [] for side in SIDES}
    for rev, *hit in sorted(execute(conn, statement("detect"))):
        hits[rev].append(hit)
    traces = defaultdict(set)
    for rev, outer, inner, label, call, src, route in execute(conn, statement("trace")):
        traces[rev, outer, inner, label, call].add((src, tuple(route)))
    return {rev: _revision(conn, graphs[rev], hits[rev], traces) for rev in SIDES}
