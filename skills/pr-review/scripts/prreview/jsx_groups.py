"""Keep every JSX selection route. Group comparisons by two sole-child chains."""

from bisect import bisect_left
from collections import Counter, defaultdict
from pathlib import Path
import re

from .core import Problem, require
from .snapshot import allowed

DEPTH = 5
CHANNELS = ("link", "change", "shape")


def _address(p):
    return f"{p['side']}/{p['path']}:{p['line']}:{p['column']}"


class _Sources:
    """Check positions in the same UTF-16 units used by the TypeScript compiler."""

    def __init__(self, root):
        require(not root.is_symlink(), "JSX の入力先が不正です。")
        self.root = root.resolve(strict=True)
        self.cache = {}

    def offset(self, at):
        side, path = at["side"], at["path"]
        if (side, path) not in self.cache:
            require(side in ("repo", "before") and allowed(path), "JSX の参照先が対象外です。")
            file = self.root / side / path
            require(file.resolve() == file and file.is_file(), "JSX の参照先が入力にありません。")
            data = file.read_bytes().decode("utf-8")
            starts = [0]
            previous = 0
            for m in re.finditer(r"\r\n|[\r\n\u2028\u2029]", data):
                starts.append(starts[-1] + len(data[previous:m.end()].encode("utf-16-le")) // 2)
                previous = m.end()
            self.cache[side, path] = starts, data.encode("utf-16-le")
        starts, data = self.cache[side, path]
        line, col = at["line"], at["column"]
        require(type(line) is type(col) is int and 1 <= line <= len(starts) and col > 0,
                "JSX の行・列が不正です。")
        offset = starts[line - 1] + col - 1
        require(offset < (starts[line] if line < len(starts) else len(data) // 2), "JSX の列が範囲外です。")
        return offset

    def check(self, node):
        start, end = node["start"], node["end"]
        require(type(start) is type(end) is int and self.offset(node) == start < end, "JSX の位置が不正です。")
        starts, data = self.cache[node["side"], node["path"]]
        require(data[2*start:2*start+2] == b"<\0" and data[2*end-2:2*end] == b">\0", "JSX の範囲が不正です。")
        last = bisect_left(starts, end)
        require(node.get("endLine", last) == last and node["line"] <= node.get("openEndLine", node["line"]) <= last,
                "JSX の終了行が不正です。")
        for fn in node["handlers"]:
            require(start <= self.offset(fn["site"]) < end and self.offset(fn["declaration"]) == fn["start"]
                    and fn["declaration"]["line"] <= fn.get("endLine", len(starts)) <= len(starts)
                    and all(fn[k][t] == node[t] for k in ("site", "declaration") for t in ("side", "path")),
                    "JSX の関数の位置が不正です。")
        for relation in node["related"]:
            for trail in relation["use"]:
                for step in trail:
                    self.offset(step["at"])


def _supplied(node, fn):
    return any(all(fn[k] == v for k, v in item.items()) for item in node["handlers"])


def _tree(root, scan):
    sites, locs = scan["sites"], scan["locations"]
    nodes = {k: dict(n) for k, n in scan["nodes"].items()}
    require(sites.keys() == locs.keys() and len(set(locs.values())) == len(locs), "JSX の位置対応が不完全です。")
    for key, site in sites.items():
        at = locs[key]
        require(re.fullmatch(r"[qv][0-9]+", key) and site["side"] == ("repo" if key[0] == "q" else "before")
                and _address(site) == at and nodes[at]["tag"] == site["tag"], "JSX の要素が一致しません。")
        for field in ("openEndLine", "endLine", "truncated"):
            if field in site:
                require(nodes[at].get(field, site[field]) == site[field], "JSX の範囲が一致しません。")
                nodes[at][field] = site[field]

    sources = _Sources(root)
    children = Counter(n["parent"] for n in nodes.values())
    for key, node in nodes.items():
        sources.check(node)
        parent = node["parent"]
        require(key == _address(node) and type(node["single"]) is bool
                and (not node["single"] or (parent is not None and children[parent] == 1))
                and (node["single"] or not node["related"]), "JSX の親子関係が不正です。")
        if parent is None:
            continue
        outer = nodes[parent]
        # Strict containment also excludes cycles beyond a chain boundary.
        require(all(node[k] == outer[k] for k in ("side", "path"))
                and outer["start"] < node["start"] < node["end"] < outer["end"], "JSX の親の範囲が不正です。")
        for r in node["related"]:
            require(_supplied(node, r["child"]) and _supplied(outer, r["parent"])
                    and r["child"]["start"] == r["parent"]["start"], "親と子の関数が一致しません。")

    reached = set()
    for at in locs.values():
        while at is not None and at not in reached:
            reached.add(at)
            at = nodes[at]["parent"]
    require(reached == nodes.keys(), "候補と対応しない JSX 要素があります。")
    return nodes


def _routes(scan):
    sites, totals = scan["sites"], scan["totals"]
    require({k for k in sites if k.startswith("q")} == totals.keys(), "JSX の起点が不足しています。")
    require(scan.get("keep", DEPTH) == DEPTH, "JSX の候補件数の上限が一致しません。")
    if "coverage" in scan:
        coverage = scan["coverage"]
        paths = Counter(sites[q]["path"] for q in totals)
        require(coverage["querySites"] == len(totals) and all(
            totals[q]["shape"] == coverage["candidateSites"]
            and totals[q]["change"] == len(totals) - paths[sites[q]["path"]]
            for q in totals), "JSX の検索対象と経路別件数が一致しません。")
    buckets = defaultdict(list)
    for row in scan["rows"]:
        q, c, channel = row["q"], row["c"], row["channel"]
        require(q in totals and channel in CHANNELS and sites[q]["path"] != sites[c]["path"]
                and row["thin"] in (None, "static", "noAnchor") and type(row["primary"]) is bool
                and type(row["score"]) in (int, float) and 0 <= row["score"] <= 1
                and (channel == "link" or (channel == "change") == (c in totals)), "JSX の比較経路が不正です。")
        buckets[q, channel].append(row)

    pairs = defaultdict(list)
    for q in sorted(totals):
        require(totals[q].keys() == set(CHANNELS), "JSX の経路別件数が不足しています。")
        for channel in CHANNELS:
            count, rows = totals[q][channel], sorted(buckets[q, channel], key=lambda r: r["rank"])
            require(type(count) is int and count >= 0 and len(rows) == min(count, DEPTH)
                    and len({r["c"] for r in rows}) == len(rows), "JSX の順位に重複または欠落があります。")
            for i, row in enumerate(rows, 1):
                lo, hi = row["tieStart"], row["tieEnd"]
                require(type(lo) is type(hi) is type(row["rank"]) is int and row["rank"] == i
                        and 1 <= lo <= i <= hi <= count, "JSX の順位・同点範囲が不正です。")
                if i > 1:
                    prev = rows[i - 2]
                    previous = (channel == "link" and prev["primary"], prev["score"])
                    current = (channel == "link" and row["primary"], row["score"])
                    require(previous >= current, "JSX の順位と類似度が一致しません。")
                    same = previous == current
                    require((lo, hi) == (prev["tieStart"], prev["tieEnd"]) if same
                            else lo == i and prev["tieEnd"] == i - 1, "JSX の同点範囲が一致しません。")
                pairs[tuple(sorted((q, row["c"])))].append(row)
    return pairs


def _chain(nodes, at):
    yield at
    while nodes[at]["single"]:
        at = nodes[at]["parent"]
        yield at


def _proofs(nodes, a, b):
    """Each side shares a local handler. Across sides compare declarations and prop roles."""
    for left in _chain(nodes, a):
        x = nodes[left]
        if not x["related"] or not x["owner"]:
            continue
        for right in _chain(nodes, b):
            y = nodes[right]
            if not y["related"] or x["owner"] != y["owner"]:
                continue
            pa, pb = x["parent"], y["parent"]
            if not nodes[pa]["owner"] or nodes[pa]["owner"] != nodes[pb]["owner"]:
                continue
            for r in x["related"]:
                for s in y["related"]:
                    if all(r[k]["prop"] == s[k]["prop"] for k in ("child", "parent")):
                        yield (pa, pb), dict(left=dict(at=pa, via=left, **r), right=dict(at=pb, via=right, **s))


def _group(nodes, locs, pairs):
    # Keep the lexical order of scanner IDs (including q10 before q2) for reproducible IDs.
    bundles, references, held = {}, [], set()
    direct = {}
    for (q, c), routes in sorted(pairs.items()):
        a, b = locs[q], locs[c]
        pair = tuple(sorted((a, b)))
        thin = routes[0]["thin"]
        require(all(r["thin"] == thin and r["score"] == routes[0]["score"] for r in routes),
                "同じ JSX の組で判定が一致しません。")
        tie = all(r["tieEnd"] > DEPTH for r in routes)
        if thin or tie:
            held.add(pair)
            references.append(dict(id=f"V{len(references)+1:03}", a=a, b=b, routes=routes, thin=thin, tie=tie))
            continue
        roots = tuple(sorted(list(_chain(nodes, k))[-1] for k in pair))
        members = bundles.setdefault(roots, [])
        members.append(dict(a=a, b=b, routes=routes, proof=[]))
        direct[pair] = members[-1]

    groups, comparisons = [], []
    by_root = defaultdict(list)
    for roots, members in bundles.items():
        gid = f"J{len(groups)+1:03}"
        parents = {}
        for row in members:
            row["id"] = f"R{len(comparisons)+1:03}"
            comparisons.append(row)
            for key, proof in _proofs(nodes, *sorted((row["a"], row["b"]))):
                if key in held:
                    continue  # A reference can never become a required comparison.
                if key in direct:
                    target = direct[key]
                else:
                    a, b = key if nodes[key[0]]["side"] == "repo" else key[::-1]
                    target = parents.setdefault(key, dict(a=a, b=b, routes=[], proof=[]))
                target["proof"].append(dict(source=row["id"], **proof))
        for key in sorted(parents):
            row = parents[key]
            row["id"] = f"R{len(comparisons)+1:03}"
            comparisons.append(row)
            members.append(row)
        groups.append(dict(id=gid, roots=list(roots), comparisons=[r["id"] for r in members]))
        for root in roots:
            if nodes[root]["side"] == "repo":
                by_root[root].append(gid)

    entries, first = [], {}
    for root, ids in sorted(by_root.items()):
        entry = f"I{len(entries)+1:02}"
        entries.append(dict(id=entry, root=root, groups=ids))
        for gid in ids:
            first.setdefault(gid, entry)
    for g in groups:
        g["entry"] = first[g["id"]]

    require(Counter(rid for g in groups for rid in g["comparisons"]) == Counter(r["id"] for r in comparisons)
            and len({frozenset((r["a"], r["b"])) for r in comparisons + references}) == len(comparisons) + len(references)
            and len(direct) + len(references) == len(pairs), "JSX の比較の対応に重複または欠落があります。")
    return entries, groups, comparisons, references


def build(root: Path, scan: dict) -> dict:
    """Map scanner routes to the review index. Reject incomplete scanner output."""
    try:
        nodes = _tree(root, scan)
        pairs = _routes(scan)
        locs, totals = scan["locations"], scan["totals"]
        entries, groups, comparisons, references = _group(nodes, locs, pairs)
        for n in nodes.values():
            del n["related"]  # Matched trails are kept on their comparison.
        unpaired = sorted(q for q, channels in totals.items() if not any(channels.values()))
        counts = dict(entries=len(entries), groups=len(groups), comparisons=len(comparisons),
                      references=len(references), routes=len(scan["rows"]), pairs=len(pairs),
                      parents=sum(not row["routes"] for row in comparisons), queries=len(totals))
        return dict(entries=entries, groups=groups, comparisons=comparisons, references=references,
                    nodes=nodes, locations=locs, totals=totals, unpaired=unpaired, counts=counts,
                    **{k: scan[k] for k in ("coverage", "limits") if k in scan})
    except (KeyError, TypeError, IndexError, OSError, ValueError, AttributeError) as exc:
        raise Problem("JSX の解析結果と保存済みの入力を照合できません。") from exc
