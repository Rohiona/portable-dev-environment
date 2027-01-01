"""Compare two syntax graphs. Traverse consumers, then collect inputs as evidence."""

from collections import Counter, defaultdict, deque


def bucket(values, key):
    groups = defaultdict(list)
    for value in values:
        index = key(value)
        if index is not None:
            groups[index].append(value)
    return groups


def difference(a, b, mode):
    if mode == "rename":
        return "same", "定数の名前だけが異なる候補"
    if all(a[k] != b[k] for k in ("sig", "normal", "surface")):
        return "direct", "式または型の構造が変化"
    if a["guard"] != b["guard"] and a["normalGuard"] != b["normalGuard"]:
        return "guard", "実行条件が変化"
    if a["sig"] == b["sig"]:
        return "same", "同じ式・条件"
    if a["normal"] == b["normal"]:
        return "same", "名前の差を除くと同形"
    return "same", "変更は内側の式に限定"


def pair(before, after):
    """Match unchanged syntax first. Never pair ambiguous edits by occurrence."""
    units = [[u for u in graph["units"] if u["focus"] and not u.get("virtual")]
             for graph in (before, after)]
    changes = [{}, {}]
    keys = [
        ("exact", lambda u: (u["scopeKey"], u["sig"], str(u["guard"]))),
        ("same", lambda u: (u["scopeKey"], u["sig"])),
        ("normalized", lambda u: (u["scopeKey"], u["normal"])),
        ("edit", lambda u: u["scopeKey"]),
        ("rename", lambda u: (u["rename"], str(u["guard"])) if u.get("rename") else None),
    ]
    for mode, key in keys:
        old, new = [bucket((u for u in side if u["id"] not in assigned), key)
                    for side, assigned in zip(units, changes)]
        for k, left in old.items():
            right = new.get(k, [])
            if len(left) != len(right) or (len(left) > 1 and mode != "exact"):
                continue
            for a, b in zip(left, right):
                kind, why = difference(a, b, mode)
                changes[0][a["id"]] = dict(kind=kind, why=why, peer=b["id"])
                changes[1][b["id"]] = dict(kind=kind, why=why, peer=a["id"])

    for i, side in enumerate(units):
        others = bucket(units[1 - i], lambda u: u["scopeKey"])
        for u in side:
            if u["id"] in changes[i]:
                continue
            same = [v for v in others[u["scopeKey"]]
                    if v["sig"] == u["sig"] or v["normal"] == u["normal"]]
            if same and not any(v["guard"] == u["guard"] for v in same):
                kind, why = "guard", "同じ式が別の分岐に存在。1対1対応は未確定"
            elif same:
                kind, why = "unclear", "同じ式が複数あり対応未確定"
            else:
                kind, why = "direct", "削除・移動・置換候補" if i == 0 else "追加・移動・置換候補"
            changes[i][u["id"]] = dict(kind=kind, why=why, peer=None)
    return changes


def cross_call(stack, port, reason, gaps, reverse=False):
    """A return may only cross the matching call site. Reverse this rule for inputs."""
    if not port:
        return stack
    if reason.startswith("戻り値") != reverse:
        if stack and stack[-1] != port:
            return None
        return stack[:-1]
    if len(stack) >= 5:
        gaps["backward calls" if reverse else "call depth"] += 1
        return None
    return stack + (port,)


def route(graph, changes, cutoff=12):
    nodes = graph["units"]
    back, forward = defaultdict(list), defaultdict(list)
    for a, b, kind, port in graph["edges"]:
        forward[a].append((b, kind, port))
        back[b].append((a, kind, port))
    classified, support = {}, {}
    queue, seen, limits = deque(), set(), Counter()

    def push(k, tag, why, path, stack):
        if (k, stack) in seen:
            return
        seen.add((k, stack))
        classified.setdefault(k, dict(tag=tag, detail=why, path=path))
        if len(path) >= cutoff:
            limits["depth"] += 1
        else:
            queue.append((k, path, stack))

    # A change inside a function or element does not make the entire wrapper a seed.
    for k, change in sorted(changes.items()):
        if change["kind"] == "direct" and not nodes[k].get("shell"):
            push(k, "direct", change["why"], [k], ())
    for k, change in changes.items():
        if change["kind"] == "guard" and not nodes[k].get("shell"):
            seeds = [s for s, why, _ in back[k] if why.startswith("条件") and s in classified]
            if seeds:
                push(k, "impact", "変更された実行条件", [seeds[0], k], ())
            else:
                push(k, "impact", change["why"], [k], ())
    while queue:
        k, path, stack = queue.popleft()
        for dest, reason, port in forward[k]:
            node = nodes[dest]
            if dest in path or (node.get("shell") and reason != "再実行の契機"):
                continue
            if node.get("virtual") and not forward[dest]:
                continue
            nxt = cross_call(stack, port, reason, limits)
            if nxt is None:
                continue
            if node["focus"] or len(path) < 9:
                push(dest, "impact", reason, path + [dest], nxt)
            else:
                limits["neighbour depth"] += 1

    for k, change in changes.items():
        if k in classified:
            continue
        if change["kind"] == "unclear":
            classified[k] = dict(tag="unknown", detail=change["why"], path=[])
        elif nodes[k].get("shell") and change["kind"] == "direct" and change["peer"] is None:
            classified[k] = dict(tag="unknown", detail="外側の構文を一意に対応付けられない", path=[])

    # A shared input must not promote its other consumers to affected status.
    live = [k for k, v in classified.items() if nodes[k]["focus"] and v["tag"] in ("direct", "impact")]
    queue.extend((k, [k], ()) for k in live)
    seen = {(k, ()) for k in live}
    while queue:
        k, path, stack = queue.popleft()
        for src, reason, port in back[k]:
            if src in path:
                continue
            nxt = cross_call(stack, port, reason, limits, reverse=True)
            if nxt is None or (src, nxt) in seen:
                continue
            seen.add((src, nxt))
            trail = [src] + path
            if src not in classified:
                support.setdefault(src, trail)
            if len(trail) < cutoff:
                queue.append((src, trail, nxt))
            else:
                limits["backward depth"] += 1
    for k, change in changes.items():
        if k in classified:
            continue
        if nodes[k].get("shell"):
            why = "関数・描画など外側の構文。内側を個別に追跡"
        elif k in support:
            why = "入力側の根拠。逆参照からは広げない"
        else:
            why = change["why"] + "。追跡範囲内で変更からの経路なし"
        classified[k] = dict(tag="other", detail=why, path=[])
    return dict(changes=changes, classified=classified, support=support, limits=dict(limits))


def analyse(before, after):
    graphs = before, after
    states = [route(graph, changes) for graph, changes in zip(graphs, pair(*graphs))]
    # A removed condition or producer may leave a path only in the old graph.
    snapshot = [state["classified"].copy() for state in states]
    for i, state in enumerate(states):
        for k, change in state["changes"].items():
            peer = change["peer"]
            if peer is None or graphs[i]["units"][k].get("shell"):
                continue
            opposite = snapshot[1 - i][peer]
            if snapshot[i][k]["tag"] == "other" and opposite["tag"] == "impact":
                state["classified"][k] = dict(tag="impact", detail="反対の版で変更からの経路あり",
                                               path=[], opposite=opposite["path"])
    return states
