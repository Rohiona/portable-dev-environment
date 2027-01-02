"""Turn a typed path into a compact question plus separately addressable source evidence."""

import hashlib
from functools import lru_cache

from .core import require
from .snapshot import MAX_FILE, allowed


def _followup(index, calls):
    """Also show where a branch marks state as processed after its call."""
    for call in calls:
        for slot in index.to(call, "WRITES"):
            todo = list(index.to(slot, "DISPATCH"))
            seen = set()
            while todo:
                action = todo.pop()
                if action in seen:
                    continue
                seen.add(action)
                for write in index.to(action, "INVOKES"):
                    if index.to(write, "WRITES"):
                        yield write
                        for transform in index.to(write, "TRANSFORM"):
                            yield from index.to(transform, "YIELDS_FIELD")
                            todo.append(transform)


def _route(index, path):
    out = []
    for i in path:
        n = index.data[i]
        if n.kind in ("CallExpression", "NewExpression", "VariableDeclaration") and (
            index.to(i, "WRITES") or index.to(i, "CALLS") or index.incoming(i, "WRITES")
            or index.to(i, "WATCHES") or index.to(i, "DURING_UPDATE")
        ):
            out.append(f"{n.name[:134]}@{n.lo}")
    return " → ".join(out)


def _source(root, tree):
    # Only expose text from the frozen and hashed files. Never consult the checkout
    # or trust a path stored in a graph on its own.
    root = root.resolve(strict=True)

    @lru_cache(maxsize=16)
    def lines(rev, file):
        require(file in tree[rev] and allowed(file), "全体グラフの参照先が収録範囲の外です。")
        path = root / rev / file
        require(path.resolve() == path and path.is_file() and path.stat().st_size <= MAX_FILE,
                "全体グラフの参照先を確認できません。")
        raw = path.read_bytes()
        expected = tree[rev][file]
        h = hashlib.sha1() if len(expected) == 40 else hashlib.sha256()
        h.update(f"blob {len(raw)}\0".encode())
        h.update(raw)
        require(h.hexdigest() == expected, "全体グラフの根拠ファイルが変更されています。")
        return raw.decode("utf-8").split("\n")

    def excerpt(node, block=False):
        content = lines(node.rev, node.file)
        require(1 <= node.lo <= node.hi <= len(content), "全体グラフの根拠行が不正です。")
        if block and node.kind == "CallExpression" and node.hi - node.lo <= 14:
            return "\n".join(content[node.lo-1:node.hi])[:2400]
        return content[node.lo-1].strip()[:200]
    return excerpt


def _record(index, excerpt, row, key):
    nodes = index.data
    old, new, mode = row["old"], row["new"], row["gate"][1]
    tail, path = row["consequence"], row["path"]
    tag = f"{row['field']}={row['value']}"
    anchors = {}

    def spot(i):
        # Register the actual path, even when two files share a basename.
        anchors[nodes[i].ref] = None
        return nodes[i].ref.rsplit("/", 1)[-1]

    def line(i):
        return spot(i) + " " + excerpt(nodes[i])

    def conditions(i):
        return ", ".join(prefix + nodes[c].name[:134] for label, prefix in (
            ("IF_TRUE", "+"), ("IF_FALSE", "−")) for c in index.to(i, label))

    lines = [
        "変更前後の画面条件と更新先の比較。各問いに個別に回答する。静的に得た候補で、"
        "旧画面の利用、実行時の到達、データの一致は未証明。別の操作が必要な経路を区別する。",
        "旧 " + line(old), "現 " + line(new), "操作 " + line(path[1]),
    ]
    more = []
    if row["kind"] == "reject":
        lines.extend(["生成 " + line(row["source"][-1]), "伝達 " + _route(index, path),
                      "分岐 " + line(tail[0]) + "  " + conditions(tail[0]),
                      "判定 " + line(tail[-1]), "結果 " + line(tail[-2])])
        ask = f"問い　この経路で {tag} を含む値を渡せるか。拒否されるなら、どの操作で防ぐべきか。"
    else:
        edit = row["edit"]
        lines.extend([
            "次の操作 " + line(edit[1]) + " → " + line(edit[3]),
            "伝達 " + _route(index, path),
            "更新 " + line(row["source"][1]) + " → " + line(row["source"][-1]),
            "この条件での呼出し " + ", ".join(spot(i) + " " + nodes[i].name for i in row["allowed"]),
            "別分岐 " + line(tail[0]) + "  " + conditions(tail[0]), "処理対象 " + line(tail[-1]),
        ])
        more = list(dict.fromkeys(_followup(index, row["allowed"])))
        if more:
            lines.append("後続の書き込み " + " ｜ ".join(line(i) for i in more[:6]))
        ask = (f"問い　別の操作で生じる {tag} は {mode} の分岐でも処理されるか。"
               "処理されず完了扱いになる経路や、別の反映先を確認する。")

    route = [old, new, *row["ui"], *path, *row["edit"], *row["source"], *tail, *row["allowed"], *more]
    predicates = [g for i in route for label in ("IF_TRUE", "IF_FALSE") for g in index.to(i, label)]
    trace = [dict(node=i, ref=nodes[i].ref, kind=nodes[i].kind, name=nodes[i].name,
                  changed=index.changed(i), code=excerpt(nodes[i], True))
             for i in dict.fromkeys(route + predicates)]
    require(anchors.keys() <= {r["ref"] for r in trace}, "問いと根拠行の対応が不完全です。")
    question = dict(kind="条件と更新先", title=f"{key}  {mode}  条件の比較",
                    fact="\n".join(lines), ask=ask, sites=[dict(ref=r) for r in anchors], focus=True)
    return dict(id=key, question=question, trace=trace,
                oldCallerObserved=bool(index.incoming(index.owners.get(old), "RENDERS")))


def records(root, tree, index, rows):
    excerpt = _source(root, tree)
    def order(q):
        return (q["kind"], index.data[q["new"]].file, index.data[q["path"][1]].lo,
                index.data[q["allowed"][0]].lo, q["new"], q["path"], q["consequence"])
    return [_record(index, excerpt, row, f"Q{i}") for i, row in enumerate(sorted(rows, key=order), 1)]
