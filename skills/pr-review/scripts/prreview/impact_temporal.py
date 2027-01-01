"""Compare shared branch predicates by declaration, independently of group unions."""

from .impact_graph import bucket


def single_routes(flow):
    """Multiple paths from one definition count once per branch and local declaration."""
    paths = bucket(flow["routes"], lambda r: (r["sourceId"], r["branch"], r["calleeLocal"]))
    result = []
    for _, rows in sorted(paths.items()):
        sample = min(rows, key=lambda r: (len(r["hops"]), r["hops"][-1]["at"]["start"]))
        result.append(dict(sample, touched=any(r["touched"] for r in rows),
                           ambiguous=any(r["ambiguous"] for r in rows), pathCount=len(rows)))
    return result


def predicate(row):
    return row["shape"], row["branch"]


def families(rows):
    groups = bucket((r for r in rows if r["comparisons"] >= 2), lambda r: (r["calleeLocal"], predicate(r)))
    return [items for items in groups.values() if len(items) >= 2]


def pair(before, after):
    old, new = [bucket(rows, lambda r: (r["origin"], r["callee"])) for rows in (before, after)]
    forward, reverse = {}, {}
    for key, left in old.items():
        right = new.get(key, [])
        if not right or any(r["ambiguous"] for r in left + right):
            continue
        if len(left) == len(right) == 1:
            pairs = [(left[0], right[0])]
        else:
            a, b = [bucket(rows, lambda r: r["rootName"]) for rows in (left, right)]
            pairs = [(items[0], b[name][0]) for name, items in a.items()
                     if name and len(items) == len(b[name]) == 1]
        for x, y in pairs:
            forward[id(x)] = y
            reverse[id(y)] = x
    return forward, reverse


def compare(previous, current):
    before, after = map(single_routes, (previous, current))
    forward, reverse = pair(before, after)
    used = set()
    groups = []
    for old in families(before):
        pairs = [(x, forward[id(x)]) for x in old if id(x) in forward]
        if not any(v["touched"] for v in old) and not any(y["touched"] for _, y in pairs):
            continue
        if len(pairs) < len(old):
            groups.append(dict(kind="unpaired", reason="削除・移動または対応未確定",
                               before=old, after=[y for _, y in pairs]))
        if len({predicate(y) for _, y in pairs}) < 2:
            continue
        changed = [i for i, (x, y) in enumerate(pairs) if predicate(x) != predicate(y)]
        if any(pairs[i][0]["touched"] or pairs[i][1]["touched"] for i in changed):
            used.update(id(y) for _, y in pairs)
            groups.append(dict(kind="drift", reason="以前同じだった条件の一部が変化",
                               before=[x for x, _ in pairs], after=[y for _, y in pairs], different=changed))

    for now in families(after):
        if not any(v["touched"] for v in now) or all(id(v) in used for v in now):
            continue
        prior = [reverse[id(v)] for v in now if id(v) in reverse]
        if any(v["ambiguous"] for v in now):
            kind, reason = "unpaired", "同名の呼び先が複数あり対応未確定"
        elif (len(prior) == len(now) == len({x["sourceId"] for x in prior})
              and all(x["comparisons"] >= 2 for x in prior)
              and len({(x["calleeLocal"], predicate(x)) for x in prior}) == 1):
            kind = "aligned"
            reason = "同時に変更" if predicate(prior[0]) != predicate(now[0]) else "同じまま"
        else:
            kind, reason = "repeat", "同じ判定で同じ処理を呼ぶ候補"
        groups.append(dict(kind=kind, reason=reason, before=prior, after=now))
    return groups
