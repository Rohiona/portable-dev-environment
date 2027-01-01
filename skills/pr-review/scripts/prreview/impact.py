"""Assemble the frozen scanner output into reviewable, source-bound groups."""

from collections import Counter, defaultdict
from pathlib import Path

from .core import load, require
from .impact_graph import analyse
from .impact_partition import Partition
from .impact_temporal import compare
from .snapshot import allowed

SIDES = ("before", "repo")
TAGS = {"direct": "直接", "impact": "影響候補", "unknown": "未解決", "other": "参考"}
AXES = {"vertical": "縦", "horizontal": "横", "temporal": "時間"}


def span(row):
    return row["file"], row["start"], row["end"], row["kind"]


def compact(value, limit=120):
    text = " ".join(value.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


class Sources:
    def __init__(self, root, files):
        require(not root.is_symlink(), "入力の場所を確認してください。")
        self.root = root.resolve(strict=True)
        self.cache = {}
        self.changed = {}
        for entry in files:
            name = entry["path"]
            require(allowed(name), "対象外のファイルです。")
            for side in SIDES:
                self.changed[side, name] = set(entry[side])
                for n in entry[side]:
                    self.ref(side, dict(file=name, line=n))

    def lines(self, side, name):
        if (side, name) not in self.cache:
            require(side in SIDES and allowed(name), "対象外の参照先です。")
            path = self.root / side / name
            require(path.resolve() == path and path.is_file(), "参照先が保存済み入力にありません。")
            self.cache[side, name] = path.read_text(encoding="utf-8").splitlines()
        return self.cache[side, name]

    def ref(self, side, item):
        name, line = item["file"], item["line"]
        require(type(line) is int and 1 <= line <= len(self.lines(side, name)), "参照行が範囲外です。")
        return f"{side}/{name}:{line}"

    def aligned(self, name):
        old, new = [[(n, text) for n, text in enumerate(self.lines(side, name), 1)
                     if n not in self.changed[side, name]] for side in SIDES]
        if [s for _, s in old] != [s for _, s in new]:
            return []
        return [(i, j, s.strip()) for (i, s), (j, _) in zip(old, new)]


class Review:
    def __init__(self, sources, groups):
        self.sources = sources
        self.groups = [dict(g, refs={}, lines=[], tags=Counter()) for g in groups]
        self.by_pos = {n: group for group in self.groups for n in group["members"]}
        self.places = defaultdict(list)
        self.fallback = {}
        self.gaps, self.extras, self.rows = [], [], []
        self.covered = set()
        self.shared = []

    def attach(self, side, item):
        """Prefer the smallest enclosing transfer. Mark proximity separately."""
        line, name = item["line"], item["file"]

        def rank(pair):
            node, group = pair
            return (max(0, node["line"] - line, line - node["last"]),
                    node["last"] - node["line"], abs(node["line"] - line))

        candidates = self.places[side, name]
        if candidates:
            best = min(candidates, key=rank)
            return best[1], rank(best)[0] > 0
        if name not in self.fallback:
            group = dict(id=f"G{len(self.groups) + 1:02d}", refs={}, lines=[], tags=Counter(),
                         edges=[], members=[])
            self.groups.append(group)
            self.fallback[name] = group
        return self.fallback[name], True

    def locate(self, group, side, node):
        ref = self.sources.ref(side, node)
        group["refs"].setdefault(ref, f"［{len(group['refs']) + 1}］")
        return ref

    def marker(self, group, side, node):
        return group["refs"][self.locate(group, side, node)]

    def trace(self, group, graph, ids):
        return " → ".join(self.marker(group, graph["side"], graph["units"][i]) for i in ids)

    def gap(self, group, reason, ref=None):
        self.gaps.append(dict(group=group["id"], reason=reason, ref=ref))
        group["lines"].append("未解決 " + group["refs"].get(ref, "") + " " + reason)

    def cover(self, side, node):
        changed = self.sources.changed[side, node["file"]]
        span_lines = range(node["line"], node["last"] + 1)
        for line in min((changed, span_lines), key=len):
            if line in changed and line in span_lines:
                self.covered.add((side, node["file"], line))

    def transfer(self, row, unit, node, state, graphs):
        side, pos = row["side"], row["position"]
        group = self.by_pos[pos]
        self.places[side, node["file"]].append((node, group))
        self.cover(side, node)
        info = state["classified"][node["id"]]
        tag, detail = info["tag"], info["detail"]
        ref = self.locate(group, side, node)
        if node["last"] > node["line"]:
            spans = group.setdefault("spans", {})
            spans[ref] = max(spans.get(ref, 0), node["last"])
        source, target = row["source"], row["target"]
        links = [step.get("span") or step.get("at") for step in source["path"]]
        links.extend([target.get("declaration"), target.get("binding")])
        addresses = dict.fromkeys(self.locate(group, side, item) for item in links if item)
        uses = [compact(use["use"], 42) + " " + self.marker(group, side, use["at"]) for use in target["uses"]]
        value = row["columns"][2]
        if source["expression"] != source["name"]:
            value += " ← " + compact(source["expression"])
        group["lines"].append(f"{pos}｜{TAGS[tag]}｜{group['refs'][ref]}｜{row['columns'][1]} {row['owner']}｜"
                              f"{value}〔{source['stop']}〕 → {compact(target['name'])}〔{target['status']}〕｜{detail}")
        addresses.pop(ref, None)
        if addresses:
            group["lines"].append(f"生成・受け取り {pos} " + "、".join(group["refs"][v] for v in addresses))
        if uses:
            group["lines"].append(f"利用 {pos} " + "、".join(uses))
        for kind, condition, location in unit["guards"]:
            name, line = location.rsplit(":", 1)
            at = self.marker(group, side, dict(file=name, line=int(line)))
            group["lines"].append(f"分岐 {pos} {kind} {compact(condition)} {at}")
        if tag == "impact":
            other = "before" if side == "repo" else "repo"
            trace = self.trace(group, graphs[side if info["path"] else other], info["path"] or info["opposite"])
            group["lines"].append(f"影響候補 {pos} {trace}")
        if tag == "unknown":
            self.gap(group, detail, ref)
        for reason in (source["stop"], target["status"]):
            if "未解決" in reason or reason in ("上限", "循環", "再代入可能", "展開", "空"):
                self.gaps.append(dict(group=group["id"], reason=reason, ref=ref))
        group["tags"][tag] += 1
        self.rows.append(dict(pos=pos, group=group["id"], side=side, unit=node["id"], at=ref,
                              kind=row["kind"], target=target["name"], **info))

    def inputs(self, graph, state):
        """Show reverse dependencies and other readers without starting another forward pass."""
        side, nodes = graph["side"], graph["units"]
        support = state["support"]
        targets = {row["unit"]: self.by_pos[row["pos"]] for row in self.rows if row["side"] == side}
        for path in support.values():
            group = targets.get(path[-1])
            if group:
                group["lines"].append("参考入力 " + self.trace(group, graph, path))
        for src, dest, reason, _ in graph["edges"]:
            if src not in support or not reason.startswith("値:") or dest in support:
                continue
            source, consumer = nodes[src], nodes[dest]
            if (not source["focus"] or source["kind"] != "variable" or not consumer["focus"]
                    or consumer.get("shell") or state["classified"].get(dest, {}).get("tag") != "other"):
                continue
            end = support[src][-1]
            group = targets.get(end)
            if group is None:
                group, _ = self.attach(side, nodes[end])
            a = self.marker(group, side, source)
            b = self.marker(group, side, consumer)
            group["lines"].append(f"参考入力 {a} の別の利用先 {b} {reason}")
            self.shared.append(dict(side=side, source=src, consumer=dest, target=end, group=group["id"]))

    def supplement(self, graph, state, flow, opposite):
        side, nodes = graph["side"], graph["units"]
        assigned = {row["unit"] for row in self.rows if row["side"] == side}
        active = defaultdict(set)
        for i, info in state["classified"].items():
            node, tag = nodes[i], info["tag"]
            if node["focus"] and tag in ("direct", "impact"):
                active[node["file"]].add(node["line"])
            if i in assigned or tag == "other" or node.get("virtual"):
                continue
            if tag == "impact":
                if not info["path"]:
                    # Preserve the paired location even when the dependency was removed.
                    group, near = self.attach(side, node)
                    at = self.marker(group, side, node)
                    path = self.trace(group, opposite, info["opposite"])
                    group["lines"].append(("近接 " if near else "") + f"反対の版で影響候補 {at}　{path}")
                    continue
                start = nodes[info["path"][0]]
                group, near = self.attach(side, start)
                path = self.trace(group, graph, info["path"])
                title = "既存の式へ" if node["focus"] else "関連先へ"
                group["lines"].append(("近接 " if near else "") + title + " " + path)
                continue
            group, near = self.attach(side, node)
            ref = self.locate(group, side, node)
            self.cover(side, node)
            self.extras.append(dict(group=group["id"], ref=ref, tag=tag, near=near, unit=i, kind=node["kind"]))
            if not group["members"]:
                group["tags"][tag] += 1
            prefix = "近接 " if near and group["members"] else ""
            group["lines"].append(f"{prefix}補足 {TAGS[tag]} {group['refs'][ref]} {node['kind']} "
                                  f"{compact(node['preview'])} {info['detail']}")
            if tag == "unknown":
                self.gap(group, info["detail"], ref)
        self.inputs(graph, state)
        for name, starts in active.items():
            for n, line in enumerate(self.sources.lines(side, name), 1):
                if line.strip().startswith(("//", "/*", "* ")) and any(n + j in starts for j in (1, 2, 3)):
                    item = dict(file=name, line=n)
                    group, _ = self.attach(side, item)
                    ref = self.marker(group, side, item)
                    group["lines"].append(f"参考コメント {ref} {compact(line)}")
        issues = []
        for issue in graph["issues"]:
            if (side, issue["file"]) in self.sources.changed:
                issues.append((issue, issue["why"]))
            else:
                self.gaps.append(dict(group=None, ref=self.sources.ref(side, issue), reason=issue["why"]))
        issues.extend((v["at"], v["reason"]) for v in flow["gaps"] if v["at"]["changed"])
        for item, reason in issues:
            group, _ = self.attach(side, item)
            self.gap(group, reason, self.locate(group, side, item))
        for (revision, name), lines in self.sources.changed.items():
            if side != revision:
                continue
            for n in sorted(lines):
                if (side, name, n) not in self.covered:
                    item = dict(file=name, line=n)
                    group, _ = self.attach(side, item)
                    ref = self.locate(group, side, item)
                    self.gap(group, "受け渡しの範囲外 " + compact(self.sources.lines(side, name)[n - 1]), ref)

    def comparisons(self, result, dry):
        for g in self.groups:
            for edge in g["edges"]:
                g["lines"].append(f"{AXES[edge['axis']]} {edge['a']}–{edge['b']} {edge['why']}")
        for link in result["also"]:
            for key in ("a", "b"):
                self.by_pos[link[key]]["lines"].append(
                    f"関連 {' ↔ '.join(link['groups'])} {link['a']}–{link['b']} {link['why']}")
        for case in result["ambiguous"]:
            for n in case["old"] + case["new"]:
                self.gap(self.by_pos[n], f"変更前後の個別対応が未確定 {n}", self.rows[n - 1]["at"])
        for case in dry:
            entries = [(side, route) for side, key in zip(SIDES, ("before", "after")) for route in case[key]]
            groups = {}
            for side, route in entries:
                for point in [route["source"]] + [hop["at"] for hop in route["hops"]]:
                    if point["changed"]:
                        group, _ = self.attach(side, point)
                        groups[group["id"]] = group
            for group in groups.values():
                if case["kind"] == "unpaired":
                    self.gap(group, case["reason"])
                group["lines"].append("DRY比較 " + case["reason"])
                for side, route in entries:
                    ref = self.marker(group, side, route["source"])
                    dest = self.marker(group, side, route["hops"][-1]["at"])
                    group["lines"].append(f"{ref} {compact(route['expression'])}（{route['branch']}）"
                                          f" → {route['name']} {dest}")

    def finish(self, result, states, dry):
        for side, state in states.items():
            for reason, count in state["limits"].items():
                self.gaps.append(dict(group=None, ref=None, reason=f"{side} {reason}", count=count))
        limits = "、".join(f"{g['reason']} {g['count']}件" for g in self.gaps if "count" in g)
        for group in self.groups:
            group["refs"] = list(group["refs"])
            require(group["refs"], "根拠のない組があります。")
            scores = group.pop("tags")
            tag = next((t for t in TAGS if scores[t]), "unknown")
            group["tag"] = tag
            title = f"{TAGS[tag]} {group['refs'][0]}　受け渡し {len(group['members'])}件"
            lines = [title, *dict.fromkeys(group.pop("lines"))]
            if limits:
                lines.append("全体の追跡上限 " + limits)
            group["text"] = "\n".join(lines)
        counts = {axis: len(groups) for axis, groups in result["stages"].items()}
        tags = Counter(row["tag"] for row in self.rows)
        counts.update({tag: tags[tag] for tag in TAGS})
        counts.update(rows=len(self.rows), groups=len(self.groups), gaps=len(self.gaps),
                      extras=sum(v["tag"] == "direct" for v in self.extras),
                      dry=sum(v["kind"] in ("repeat", "drift") for v in dry))
        return dict(result, groups=self.groups, rows=self.rows, gaps=self.gaps, extras=self.extras,
                    counts=counts, dry=dry, shared=self.shared)


def assemble(root: Path, output: Path) -> dict:
    """Read only the private scan and the immutable before/ and repo/ snapshots."""
    def read(name):
        path = output / (name + ".json")
        require(not output.is_symlink() and not path.parent.is_symlink() and not path.is_symlink(),
                "解析結果の場所を確認してください。")
        return load(path)

    sources = Sources(root, read("files"))
    rows = read("all")
    graphs = {s: read("raw/" + s) for s in SIDES}
    flows = {s: read(s + "-routes") for s in SIDES}
    units = [unit for s in SIDES for unit in read("units-" + s)]
    engine = Partition(rows, units)
    engine.vertical(flows)
    engine.horizontal()
    result = engine.temporal(sources.aligned)
    states = dict(zip(SIDES, analyse(*graphs.values())))
    review = Review(sources, result["stages"]["temporal"])
    focus = {(side, span(u)): u for side, graph in graphs.items() for u in graph["units"]
             if u["focus"] and not u.get("virtual")}
    for row in rows:
        node = focus.get((row["side"], span(row)))
        require(node is not None, "値の受け渡しに対応する構文がありません。")
        review.transfer(row, engine.node[row["position"]], node, states[row["side"]], graphs)
    for side in SIDES:
        review.supplement(graphs[side], states[side], flows[side], graphs["before" if side == "repo" else "repo"])
    dry = compare(*flows.values())
    review.comparisons(result, dry)
    return review.finish(result, states, dry)
