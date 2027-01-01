"""Partition transfers by flow, comparable roles and revision. Keep weaker links separate."""

from collections import Counter, defaultdict
from itertools import combinations
import re

from .core import require
from .impact_graph import bucket


def pivot(unit):
    return min(unit["members"])


def match_overlap(left, right, index, stable):
    """Two unique, unchanged interior lines can disambiguate repeated roles."""
    def touches(units, line):
        return [u for u in units if any(index[i]["site"]["line"] < line < index[i]["site"]["end"]
                                        for i in u["members"])]

    counts = Counter(text for _, _, text in stable)
    table = defaultdict(list)
    for i, j, text in stable:
        if counts[text] != 1 or not re.search("[a-zA-Z_]", text) or text.startswith(("//", "/*", "*")):
            continue
        a, b = touches(left, i), touches(right, j)
        if len(a) == len(b) == 1:
            table[a[0]["key"], b[0]["key"]].append((i, j))
    old = Counter(a for a, _ in table)
    new = Counter(b for _, b in table)
    for x in left:
        for y in right:
            a, b = x["key"], y["key"]
            if old[a] == new[b] == 1 and len(table.get((a, b), [])) >= 2:
                yield x, y, table[a, b]


def role(unit):
    kind = unit["kind"]
    name = unit["name"]
    if kind == "operation":
        name = unit.get("opName") or name
    elif kind == "element":
        name = unit.get("element") or name
    elif kind == "result":
        name = "result"
    return unit["file"], unit["owner"], kind, name


class Partition:
    def __init__(self, rows, units):
        self.index = {r["position"]: r for r in rows}
        self.units = sorted(units, key=pivot)
        self.at = {(u["side"], u["key"]): u for u in units}
        self.node = {n: u for u in units for n in u["members"]}
        members = Counter(i for u in units for i in u["members"])
        require(list(self.index) == list(range(1, len(rows) + 1)) and members == Counter(self.index.keys())
                and len(self.at) == len(units)
                and all(self.node[i]["side"] == r["side"] and self.node[i]["file"] == r["file"]
                        for i, r in self.index.items()), "構文と値の受け渡しの対応が不完全です。")
        self.head = {i: i for i in self.index}
        self.edges, self.paths, self.ambiguous = [], [], []
        self.links, self.stages = set(), {}

    def root(self, i):
        while self.head[i] != i:
            self.head[i] = self.head[self.head[i]]
            i = self.head[i]
        return i

    def connect(self, a, b, why):
        if isinstance(a, dict):
            a = pivot(a)
        if isinstance(b, dict):
            b = pivot(b)
        p, q = self.root(a), self.root(b)
        if p == q:
            return
        require((self.axis == "temporal") == (self.index[a]["side"] != self.index[b]["side"]),
                "変更前後の接続が不正です。")
        self.head[max(p, q)] = min(p, q)
        self.edges.append(dict(a=a, b=b, why=why, axis=self.axis))

    def store(self, prefix):
        groups = bucket(self.index, self.root)
        edges = bucket(self.edges, lambda edge: self.root(edge["a"]))
        self.stages[self.axis] = [
            dict(id=f"{prefix}{i:02d}", members=groups[k], edges=edges[k])
            for i, k in enumerate(sorted(groups), 1)
        ]

    def vertical(self, flows):
        self.axis = "vertical"
        reasons = {"element": "同じJSX要素の指定", "binding": "同じ値の初期化とその引数・要素",
                   "result": "同じ戻り値の組み立て", "write": "同じ代入の右辺",
                   "operation": "同じ呼び出しや式の引数・要素"}
        related = {"declaredBy": "部品の定義とその戻り値", "parent": "戻り値の直下の要素",
                   "inAttribute": "同じ属性に渡したコールバック内の処理",
                   "callbackOf": "属性に渡す関数の戻り値"}
        readers = Counter((u["side"], k, u["line"]) for u in self.units for k in set(u["references"]))
        for u in self.units:
            side = u["side"]
            for n in sorted(u["members"])[1:]:
                self.connect(u, n, reasons.get(u["kind"], "同じ構文上の処理"))
            for field, reason in related.items():
                other = self.at.get((side, u.get(field)))
                if other:
                    self.connect(u, other, reason)
            for key in u["references"]:
                source = self.at.get((side, key))
                if not source:
                    continue
                self.links.add((pivot(source), pivot(u), "定義から利用先へ　" + source["name"]))
                if (source["kind"] == "binding" and not source.get("mutable")
                        and u["kind"] in ("binding", "operation", "write")
                        and source["owner"] == u["owner"]
                        and {x["at"] for x in source["allReads"]} == {u["line"]}
                        and readers[side, key, u["line"]] == 1):
                    self.connect(source, u, "定数 " + source["name"] + " の利用がこの式の行に集中")
            target = self.at.get((side, u.get("receiver")))
            if target and not target.get("mutable") and target["owner"] == u["owner"]:
                if u["kind"] == "write":
                    self.connect(target, u, "同じローカル変数 " + target["name"] + " に属する書き込み")
                if u["kind"] == "operation" and u["target"] and u["target"]["mode"] == "standard":
                    self.connect(target, u, "同じローカル変数 " + target["name"] + " に対するメソッド呼び出し")
            cb = self.at.get((side, u.get("inCallback")))
            if cb:
                self.links.add((pivot(cb), pivot(u), "コールバックの中の操作"))
        self.conditions(flows)
        sites = bucket(self.index, lambda i: (self.index[i]["side"], self.index[i]["file"],
                                              self.index[i]["site"]["line"]))
        for i, row in self.index.items():
            for use in row["target"]["uses"]:
                at = use["at"]
                matches = sites[row["side"], at["file"], at["line"]]
                if matches and len({self.root(x) for x in matches}) == 1:
                    self.links.add((i, min(matches), "受け側の同じ行で参照　" + row["target"]["name"]))
        self.store("V")

    def conditions(self, flows):
        files = bucket(self.index.values(), lambda x: (x["side"], x["file"]))

        def closest(side, p):
            # A surrounding component is insufficient evidence. Prefer enclosed expressions.
            rows = files[side, p["file"]]
            options = [x for x in rows if x["start"] >= p["start"] and x["end"] <= p["end"]]
            if not options:
                options = [x for x in rows if x["start"] <= p["start"] and x["end"] >= p["end"]
                           and x["site"]["line"] == p["line"]]
            if options:
                return min((abs(p["end"] - x["end"]) + abs(p["start"] - x["start"]), x["position"])
                           for x in options)[1]

        for side, flow in flows.items():
            for route in flow["routes"]:
                if not route["touched"] or route["comparisons"] < 2:
                    continue
                points = [route["source"]] + [hop["at"] for hop in route["hops"]]
                nodes = list(dict.fromkeys(i for p in points if (i := closest(side, p)) is not None))
                if not any(self.index[i]["kind"] == "variable"
                           and self.index[i]["target"]["name"] == route["rootName"] for i in nodes):
                    continue
                for a, b in zip(nodes, nodes[1:]):
                    self.connect(a, b, f"条件の流れ　{route['rootName']} → {route['name']}（{route['branch']}）")
                self.paths.append(dict(side=side, members=nodes, shape=route["shape"], branch=route["branch"],
                                       dest=route["calleeLocal"], start=route["sourceId"],
                                       name=route["name"], source=route["expression"]))

    def horizontal(self):
        self.axis = "horizontal"
        for group in bucket(self.paths, lambda r: (r["side"], r["shape"], r["dest"], r["branch"])).values():
            if len({x["start"] for x in group}) > 1:
                for item in group[1:]:
                    self.connect(group[0]["members"][0], item["members"][0],
                                 "同じ判定式から同じ宣言 " + item["name"] + " を同じ分岐で呼び出す")

        def pairs(key):
            for group in bucket(self.units, key).values():
                yield from combinations(group, 2)

        for a, b in pairs(lambda u: (u["side"], u["file"], u["owner"])
                          if u["kind"] == "result" and "/" not in u["owner"] else None):
            self.connect(a, b, "同じ処理 " + a["owner"] + " の戻り方とその条件")
        for a, b in pairs(lambda u: (u["side"], u["file"], u["owner"], u["element"]) if u["element"] else None):
            if any(not x.endswith("…") for x in set(a["ports"]) & set(b["ports"])):
                self.connect(a, b, "同じ部品の別の分岐で " + a["name"] + " の属性を比較")
        for a, b in pairs(lambda u: (u["side"], u["target"]["target"])
                          if u["target"] and u["kind"] == "binding" else None):
            shared = sorted(set(a["member"]) & set(b["member"]))
            target = a["target"]
            literal = a.get("args") and a["args"] == b.get("args") and any(a["args"])
            if target["mode"] == "local" and (shared or a.get("args") == b.get("args") == []):
                why = "共通の入力 " + ", ".join(shared) if shared else "引数なしの呼び出し"
                self.connect(a, b, "同じ関数宣言 " + target["name"] + " と" + why)
            elif (target["mode"] == "standard" and literal and a["owner"] == b["owner"]
                  and a.get("opName") == b.get("opName")):
                self.connect(a, b, "同じ処理名・標準API・同じ位置の定数　" + target["name"])
            else:
                self.links.add((pivot(a), pivot(b), "同じ呼び先　" + target["name"]))
        self.store("H")

    def temporal(self, aligned):
        self.axis = "temporal"
        for key, units in bucket(self.units, role).items():
            left = [u for u in units if u["side"] == "before"]
            right = [u for u in units if u["side"] == "repo"]
            if not left or not right:
                continue
            if len(left) == len(right) == 1:
                self.connect(left[0], right[0], "同じファイル・処理・役割の対応　" + left[0]["name"])
            elif all(len({self.root(pivot(u)) for u in side}) == 1 for side in (left, right)):
                self.connect(left[0], right[0], "同じ処理の比較集合どうし（個々の対応は未確定）　" + left[0]["name"])
            else:
                linked = set()
                for u, v, at in match_overlap(left, right, self.index, aligned(key[0])):
                    linked.update((pivot(u), pivot(v)))
                    proof = "、".join(f"{i}→{j}" for i, j in at[:2])
                    self.connect(u, v, f"共通する処理名 {u['name']} とファイル内で一意な未変更行 {proof}（計{len(at)}行）")
                if len(linked) < len(units):
                    self.ambiguous.append(dict(role=list(key), old=[pivot(u) for u in left if pivot(u) not in linked],
                                               new=[pivot(u) for u in right if pivot(u) not in linked]))
        self.store("G")
        ids = {n: g["id"] for g in self.stages["temporal"] for n in g["members"]}
        also = [dict(a=a, b=b, why=t, groups=[ids[a], ids[b]]) for a, b, t in sorted(self.links)
                if ids[a] != ids[b]]
        return dict(stages=self.stages, also=also, ambiguous=self.ambiguous, paths=self.paths)
