"""Project scanner facts and the existing review index, independently of storage.

The first projection preserves the decision query's graph. Its repo revision
also contains the cross-revision impact index (including before/ locations).
The ordered review index and contract evidence extend the original projection.
"""

from collections import defaultdict

import json

from . import contract_graph, extraction, library_evidence

# Includes the final edge from the last step to the call.
MAX_RELATIONSHIPS = 42
V1_KINDS = frozenset("""
    line input decision arm literal step call expression group transfer jsx comparison index
""".split())
V1_RELATIONS = frozenset("""
    LOCATED_AT READS MAY_READ HAS_ARM ON DEPENDS_ON SELECTED_BY RETURNS CITES
    CONTAINS_DECISION OWNS RELATED_GROUP SUPPORTS ON_TAG SOLE_CHILD_OF CHILD_OF
    COMPARES PAIRS_SITE LISTS
""".split())
RELATIONS = V1_RELATIONS | library_evidence.RELATIONS | contract_graph.RELATIONS | extraction.RELATIONS | frozenset("""
    REVIEW_ORIGIN REVIEW_ITEM REVIEW_DETAIL REVIEW_MEMBER REVIEW_HEADING REVIEW_ROOT
    REVIEW_PAIR REVIEW_ROUTE REVIEW_PROOF REVIEW_PARENT_OF REVIEW_SLICE REVIEW_FILE
    REVIEW_PACKET REVIEW_SITE
""".split())


class Graph:
    def __init__(self, rev):
        self.rev = rev
        self.vertices = {}
        self.rels = set()

    def add(self, kind, key, /, **value):
        nid = f"{kind}/{key}"
        if self.vertices.setdefault(nid, (kind, value)) != (kind, value):
            raise ValueError("conflicting source facts")
        return nid

    def edge(self, src, label, dst):
        if src not in self.vertices or dst not in self.vertices or label not in RELATIONS:
            raise ValueError("invalid graph relationship")
        self.rels.add((src, label, dst))

    def location(self, path, num):
        return self.add("line", f"{path}:{num}", file=path, line=int(num))

    def origin(self, ref):
        decl, *props = json.loads(ref)
        return self.add("input", ref, decl=decl, path=props)

    def decisions(self, data):
        def locate(nid, site):
            side = "before" if self.rev == "before" else "repo"
            self.edge(nid, "LOCATED_AT", self.location(side + "/" + site["file"], site["line"]))

        decisions, arms = {}, {}
        for point in data["points"]:
            key = point["id"]
            if key in decisions:
                raise ValueError("duplicate decision")
            vertex = decisions[key] = self.add("decision", key, **point)
            locate(vertex, point["site"])
            if point["root"]:
                self.edge(vertex, "READS", self.origin(point["root"]))
            for ref in point["origins"]:
                self.edge(vertex, "MAY_READ", self.origin(ref))
            for name, expr in point["values"].items():
                arm = arms[key, name] = self.add("arm", f"{key}/{name}", result=expr)
                self.edge(vertex, "HAS_ARM", arm)
                self.edge(arm, "ON", self.add("literal", name, value=name))

        for j, route in enumerate(data["routes"]):
            if len(route["steps"]) + 1 > MAX_RELATIONSHIPS:
                raise ValueError("traversal exceeds the supported bound")
            cursor = arms[route["start"], route["label"]]
            for k, step in enumerate(route["steps"]):
                nxt = self.add("step", f"{j}/{k}", **step)
                self.edge(cursor, "DEPENDS_ON", nxt)
                locate(nxt, step["at"])
                cursor = nxt
            call = self.add("call", j, **{k: route[k] for k in ("fields", "outputs", "fallback")})
            self.edge(cursor, "DEPENDS_ON", call)
            self.edge(call, "SELECTED_BY", decisions[route["end"]])
            if route.get("binding"):
                self.edge(call, "READS", self.origin(route["binding"]))
            for value in [*route["outputs"], route["fallback"]]:
                if value is not None:
                    self.edge(call, "RETURNS", self.add("expression", value, text=value))

        for identity, source in data.get("sources", {}).items():
            nid = self.add("review_source", identity, **source)
            if "input/" + identity in self.vertices:
                self.edge("input/" + identity, "REVIEW_ORIGIN", nid)

    def impact(self, impact):
        spans = defaultdict(list)
        for row in impact.get("groups", []):
            group = self.add("group", row["id"], category=row["tag"])
            for ref in row["refs"]:
                path, num = ref.rsplit(":", 1)
                self.edge(group, "CITES", self.location(path, int(num)))
            for ref, end in row.get("spans", {}).items():
                path, num = ref.rsplit(":", 1)
                spans[path].append((int(num), end, group))
        for nid, (kind, value) in self.vertices.items():
            if kind != "decision":
                continue
            site = value["site"]
            matches = [(b - a, g) for a, b, g in spans.get("repo/" + site["file"], [])
                       if a <= site["line"] <= site["end"] <= b]
            if matches:
                shortest = min(matches)[0]
                for width, group in matches:
                    if width == shortest:
                        self.edge(group, "CONTAINS_DECISION", nid)

        tags = defaultdict(list)
        for row in impact.get("rows", []):
            nid = self.add("transfer", row["pos"], type=row["kind"], tag=row["tag"], target=row["target"])
            self.edge("group/" + row["group"], "OWNS", nid)
            path, num = row["at"].rsplit(":", 1)
            self.edge(nid, "LOCATED_AT", self.location(path, int(num)))
            if row["kind"] == "jsx":
                tags[path].append((int(num), nid))
        for edge in impact.get("also", []):
            a, b = edge["groups"]
            self.edge("group/" + a, "RELATED_GROUP", "group/" + b)
            self.edge(f"transfer/{edge['a']}", "SUPPORTS", f"transfer/{edge['b']}")
        self._jsx(impact.get("jsx", {}), tags)

    def _jsx(self, jsx, tags):
        for key, site in jsx.get("nodes", {}).items():
            nid = self.add("jsx", key, **{k: site[k] for k in ("tag", "side", "path", "line")})
            path = site["side"] + "/" + site["path"]
            self.edge(nid, "LOCATED_AT", self.location(path, site["line"]))
            if site.get("openEndLine"):
                for line, src in tags.get(path, []):
                    if site["line"] <= line <= site["openEndLine"]:
                        self.edge(src, "ON_TAG", nid)
        for key, site in jsx.get("nodes", {}).items():
            if site.get("parent"):
                label = "SOLE_CHILD_OF" if site["single"] else "CHILD_OF"
                self.edge("jsx/" + key, label, "jsx/" + site["parent"])
        for row in jsx.get("comparisons", []) + jsx.get("references", []):
            nid = self.add("comparison", row["id"], routes=sorted({r["channel"] for r in row["routes"]}))
            for key in ("a", "b"):
                site = jsx["nodes"][row[key]]
                self.edge(nid, "COMPARES", self.location(site["side"] + "/" + site["path"], site["line"]))
                self.edge(nid, "PAIRS_SITE", "jsx/" + row[key])
        groups = {g["id"]: g["comparisons"] for g in jsx.get("groups", [])}
        for entry in jsx.get("entries", []):
            nid = self.add("index", entry["id"], root=entry["root"])
            for group in entry["groups"]:
                for comparison in groups[group]:
                    self.edge(nid, "LISTS", "comparison/" + comparison)


# Only descend through these sections. Payloads such as a question or a
# declaration remain one JSON record even when the scanner adds more fields.
_SECTIONS = {
    "plan": dict(impact="impact", questions="question", packets="packet", files="file",
                 slices="slice", units="unit", claims="claim", related="related",
                 ts_guards="guard_metric", return_use="return_metric"),
    "impact": dict(jsx="jsx", stages="stages", groups="group", rows="transfer", gaps="gap",
                   also="link", extras="extra", ambiguous="ambiguous", paths="path", shared="shared", dry="dry",
                   dryShapes="shape"),
    "stages": dict(vertical="stage", horizontal="stage", temporal="stage"),
    "jsx": dict(groups="heading", entries="entry", nodes="jsx_node", comparisons="comparison",
                references="reference", locations="location", totals="total", unpaired="unpaired"),
    "artifacts": {},
}
_ROOTS = ("plan", "artifacts")


def _records(graph, plan, artifacts):
    """Use ordered slots, including for duplicate rows. Never embed a full plan.

    Section names are data, not database labels. Escaping path components
    keeps even an unrecognized field containing '/' or '~' unambiguous.
    """
    ids = {}

    def visit(path, kind, data, split=False):
        key = "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in path)
        children = []
        if split and isinstance(data, (dict, list)):
            is_map = isinstance(data, dict)
            rows = data.items() if is_map else enumerate(data)
            for slot, value in rows:
                if kind in _SECTIONS:
                    child = _SECTIONS[kind].get(slot, "artifact" if kind == "artifacts" else "field")
                    branch = True
                elif kind == "artifact":
                    child, branch = "field", True
                else:
                    child, branch = kind, False
                children.append(visit((*path, slot), child, value, branch))
            # The graph has no inherent edge order. Keep object order too, since
            # the existing formatter sometimes iterates over dictionary keys.
            layout = dict(keys=list(data)) if is_map else dict(size=len(data))
            nid = graph.add("review_section", key, slot=path[-1], **layout)
        else:
            nid = graph.add("review_" + kind, key, slot=path[-1], value=data)
        ids[path] = nid
        for child_id in children:
            graph.edge(nid, "REVIEW_ITEM", child_id)
        return nid

    for root, data in zip(_ROOTS, (plan, artifacts)):
        visit((root,), root, data, True)
    return ids


def recover(graph):
    """Rehydrate from the repo graph, independently of database row order."""
    children = defaultdict(list)
    for src, label, dst in graph.rels:
        if label == "REVIEW_ITEM":
            children[src].append(dst)

    seen = set()

    def read(nid):
        if nid in seen or nid not in graph.vertices:
            raise ValueError("invalid review record tree")
        seen.add(nid)
        kind, detail = graph.vertices[nid]
        if kind != "review_section":
            if children[nid]:
                raise ValueError("unexpected children of review record")
            return detail["value"]
        values = {graph.vertices[child][1]["slot"]: read(child) for child in children[nid]}
        slots = detail["keys"] if "keys" in detail else range(detail["size"])
        if len(children[nid]) != len(slots) or len(values) != len(slots) or values.keys() != set(slots):
            raise ValueError("missing or duplicate review record")
        if "keys" in detail:
            return {k: values[k] for k in slots}
        return [values[i] for i in slots]

    return tuple(read("review_section/" + root) for root in _ROOTS)


def _impact_links(graph, impact, ids):
    base = ("plan", "impact")
    for i, group in enumerate(impact.get("groups", [])):
        graph.edge("group/" + group["id"], "REVIEW_DETAIL", ids[base + ("groups", i)])
    for i, row in enumerate(impact.get("rows", [])):
        graph.edge(f"transfer/{row['pos']}", "REVIEW_DETAIL", ids[base + ("rows", i)])
    for axis, stages in impact.get("stages", {}).items():
        for i, stage in enumerate(stages):
            nid = ids[base + ("stages", axis, i)]
            for pos in stage["members"]:
                graph.edge(nid, "REVIEW_MEMBER", f"transfer/{pos}")
    for field in ("gaps", "extras", "shared"):
        for i, row in enumerate(impact.get(field, [])):
            nid = ids[base + (field, i)]
            if row.get("group"):
                graph.edge("group/" + row["group"], "REVIEW_MEMBER", nid)
            if row.get("ref"):
                _site(graph, nid, row["ref"])


def _jsx_links(graph, jsx, ids):
    base = ("plan", "impact", "jsx")
    for key in jsx.get("nodes", {}):
        graph.edge("jsx/" + key, "REVIEW_DETAIL", ids[base + ("nodes", key)])
    for i, query in enumerate(jsx.get("unpaired", [])):
        graph.edge(ids[base + ("unpaired", i)], "REVIEW_SITE", "jsx/" + jsx["locations"][query])
    headings = {}
    for i, group in enumerate(jsx.get("groups", [])):
        heading = headings[group["id"]] = ids[base + ("groups", i)]
        for root in group.get("roots", []):
            graph.edge(heading, "REVIEW_ROOT", "jsx/" + root)
        for pair in group["comparisons"]:
            graph.edge(heading, "REVIEW_PAIR", "comparison/" + pair)
    for i, entry in enumerate(jsx.get("entries", [])):
        index = "index/" + entry["id"]
        graph.edge(index, "REVIEW_DETAIL", ids[base + ("entries", i)])
        graph.edge(index, "REVIEW_ROOT", "jsx/" + entry["root"])
        for gid in entry["groups"]:
            graph.edge(index, "REVIEW_HEADING", headings[gid])
    for field in ("comparisons", "references"):
        for i, pair in enumerate(jsx.get(field, [])):
            nid = "comparison/" + pair["id"]
            graph.edge(nid, "REVIEW_DETAIL", ids[base + (field, i)])
            for j, route in enumerate(pair["routes"]):
                route_id = graph.add("review_route", f"{pair['id']}/{j}", slot=j, value=route)
                graph.edge(nid, "REVIEW_ROUTE", route_id)
            for j, proof in enumerate(pair.get("proof", [])):
                proof_id = graph.add("review_proof", f"{pair['id']}/{j}", slot=j, value=proof)
                graph.edge(nid, "REVIEW_PROOF", proof_id)
                graph.edge(proof_id, "REVIEW_PARENT_OF", "comparison/" + proof["source"])


def _site(graph, nid, ref):
    """Keep supplemental lines separate from the decision query's line set."""
    if not isinstance(ref, str) or not ref.startswith(("repo/", "before/")):
        return
    path, _, number = ref.rpartition(":")
    start = number.partition("-")[0]
    if path and start.isascii() and start.isdecimal() and len(start) <= 9:
        location = f"{path}:{int(start)}"
        line = "line/" + location
        if line not in graph.vertices:
            line = graph.add("review_line", location, file=path, line=int(start))
        graph.edge(nid, "REVIEW_SITE", line)


def _plan_links(graph, plan, ids):
    files = {v["file"]: ids["plan", "files", i] for i, v in enumerate(plan.get("files", []))}
    # Each occurrence is navigable, but only an overlapping change owns the comparison.
    for i, shape in enumerate(plan.get("impact", {}).get("dryShapes", [])):
        node = ids["plan", "impact", "dryShapes", i]
        for site in shape["sites"]:
            _site(graph, node, f"repo/{site['file']}:{site['line']}")
            if site["touched"]:
                graph.edge(node, "REVIEW_FILE", files[site["file"]])
    packets = {}
    for i, packet in enumerate(plan.get("packets", [])):
        nid = packets[packet["id"]] = ids["plan", "packets", i]
        for path in packet["files"]:
            graph.edge(nid, "REVIEW_FILE", files[path])
    for i, related in enumerate(plan.get("related", [])):
        if related.get("packet"):
            graph.edge(ids["plan", "related", i], "REVIEW_PACKET", packets[related["packet"]])
    slices = {}
    for i, row in enumerate(plan.get("slices", [])):
        nid = slices[row["id"]] = ids["plan", "slices", i]
        _site(graph, nid, row.get("ref"))
    for i, question in enumerate(plan.get("questions", [])):
        nid = ids["plan", "questions", i]
        _site(graph, nid, question.get("declaration"))
        for ref in question.get("peers", []):
            _site(graph, nid, ref)
        for site in question.get("sites", []):
            if isinstance(site, dict):
                _site(graph, nid, site.get("ref"))
        for trace in question.get("trace", []):
            if isinstance(trace, dict) and trace.get("sliceId"):
                graph.edge(nid, "REVIEW_SLICE", slices[trace["sliceId"]])


def project(plan, facts, artifacts=None):
    """Project both revisions. The joint review index lives once, on repo."""
    before, repo = Graph("before"), Graph("repo")
    for graph in (before, repo):
        if graph.rev in facts:
            graph.decisions(facts[graph.rev])
    impact = plan.get("impact", {})
    repo.impact(impact)
    ids = _records(repo, plan, artifacts or {})
    _impact_links(repo, impact, ids)
    _jsx_links(repo, impact.get("jsx", {}), ids)
    _plan_links(repo, plan, ids)
    for graph in (before, repo):
        if "contracts" in facts.get(graph.rev, {}):
            contract_graph.attach(graph, facts[graph.rev]["contracts"], plan)
    return before, repo
