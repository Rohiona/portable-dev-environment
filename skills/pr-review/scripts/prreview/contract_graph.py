"""Field-specific boundaries and test evidence. No inferred runtime passes or cross-revision edges."""

from collections import defaultdict

from .core import require
from . import shared_members, test_origins


RELATIONS = test_origins.RELATIONS | shared_members.RELATIONS | frozenset("""
    DEFINES_PORT EMITS MAPS_TO CONSTRAINED_BY RECEIVES HAS_USE FORWARDS
    CHECKED_AT DELIVERS DELEGATES HAS_RESPONSE READ_AS CONTAINS_SYMBOL
    BOUNDS CONSUMES_RANGE PASSES_VIA DECLARES_CASE EXERCISES HAS_ASSERTION
    ARRANGES OBSERVES CHECKS REACHES_USE EXPECTS CORRESPONDS_TO HAS_GAP
""".split())


def location(site):
    return f"{site['file']}:{site['line']}"


def _without(row, *skip):
    return {k: v for k, v in row.items() if k not in skip}


def attach(g, facts, plan):
    """Record each declaration, call, field, use, scenario and matcher independently."""
    link = g.edge
    symbols = {}
    at = defaultdict(set)
    # Reuse source anchors from earlier analyses. The before graph stays independent.
    if g.rev == "repo":
        for r in plan["impact"].get("rows", []):
            at[r["at"]].add(f"transfer/{r['pos']}")
    from .graph_store import SCHEMA
    scope = g.add("contract_scope", "root", schema=SCHEMA, testOrigins=True, testFiles=facts.get("testFiles", []),
                  limitations=facts.get("limitations", []))

    def add(kind, key, data):
        nid = g.add(kind, key, **data)
        if data.get("site"):
            ref = g.rev + "/" + location(data["site"])
            anchor = "line/" + ref
            if anchor not in g.vertices:
                anchor = g.add("review_line", ref, file=ref.rsplit(":", 1)[0], line=data["site"]["line"])
            link(nid, "REVIEW_SITE", anchor)
        return nid

    def gap(src, reason):
        link(src, "HAS_GAP", g.add("contract_gap", src, reason=reason))

    def member(src, relation, kind, items):
        members = []
        for i, item in enumerate(items):
            dst = add(kind, f"{src}/{i}", item)
            link(src, relation, dst)
            members.append((dst, item))
        return members

    def constraint(src, entries):
        member(src, "CONSTRAINED_BY", "constraint", entries)

    for fn in facts.get("symbols", []):
        nid = symbols[fn["id"]] = add("symbol", fn["id"], _without(fn, "params", "conditions"))
        for port, param in member(nid, "DEFINES_PORT", "parameter", fn["params"]):
            if param["type"]:
                constraint(port, [dict(kind="type", text=param["type"], site=param["site"])])
        if fn["returns"]:
            constraint(nid, [dict(kind="return-type", text=fn["returns"], site=fn["declaration"])])
        for cond, data in member(nid, "CHECKED_AT", "predicate", fn["conditions"]):
            if data["kind"] == "recursion":
                link(cond, "DELEGATES", nid)
    for fn in facts.get("symbols", []):
        if fn["parent"]:
            link(symbols[fn["parent"]], "CONTAINS_SYMBOL", symbols[fn["id"]])

    for p in facts.get("ports", []):
        data = _without(p, "uses", "effects")
        port = add("port", p["id"], dict(data, site=p["actual"]))
        if p["owner"]:
            link(symbols[p["owner"]], "EMITS", port)
        for row in at[g.rev + "/" + location(p["actual"])]:
            target = g.vertices[row][1]["target"]
            if p["role"] == "jsx" and target == f"{p['name']}.{p['field']}":
                link(row, "CORRESPONDS_TO", port)
        if p["state"] == "unknown":
            gap(port, p["reason"])
        if not p["receiver"]:
            continue
        receiver = symbols[p["receiver"]]
        target = add("inlet", p["id"], dict(site=p.get("parameter"), field=p["field"], index=p["index"]))
        link(receiver, "RECEIVES", target)
        parameter = f"parameter/{receiver}/{p['index']}"
        if parameter in g.vertices:
            link(target, "CORRESPONDS_TO", parameter)
        link(port, "MAPS_TO", target)
        if p.get("declared"):
            constraint(target, [dict(kind="type", site=p["declared"], text=p.get("type", ""),
                                     optional=p.get("optional", False))])
        member(target, "HAS_USE", "read", [dict(site=u) for u in p["uses"]])
        member(target, "FORWARDS", "output", p.get("effects", []))

    for w in facts.get("wires", []):
        wire = add("request", w["id"], _without(w, "constraints", "fields", "escapes", "uses"))
        if w["owner"]:
            link(symbols[w["owner"]], "EMITS", wire)
        if w["wrapper"]:
            link(wire, "DELEGATES", add("adapter", w["id"], dict(site=w["wrapper"])))
        if w["receiver"]:
            handler = add("handler", w["id"], dict(site=w["receiver"]))
            link(wire, "DELIVERS", handler)
            receiver = w["receiver"]
            fn_id = f"{receiver['file']}@{receiver['start']}"
            if fn_id in symbols:
                link(handler, "DELEGATES", symbols[fn_id])
        else:
            gap(wire, "受信処理を一意に解決できません。")
        for i, field in enumerate(w["fields"]):
            name = field["name"]
            src = add("sent", f"{w['id']}/{i}", _without(field, "guards"))
            link(wire, "DEFINES_PORT", src)
            constraint(src, [dict(kind="sender", **v) for v in field["guards"]])
            target = add("received", f"{w['id']}/{i}", dict(field=name, site=w["receiver"]))
            link(src, "MAPS_TO", target)
            if w["receiver"]:
                link(handler, "RECEIVES", target)
            constraint(target, [c for c in w["constraints"] if c["field"] == name])
            if name in w["unchecked"]:
                gap(target, "この項目を直接判定する条件は受信処理で未特定です。")
            member(target, "HAS_USE", "field_use", [u for u in w.get("uses", []) if u["field"] == name])
        for row in w["escapes"]:
            response = add("response", str(row["site"]["start"]) + "/" + w["id"], row)
            link(wire, "HAS_RESPONSE", response)
            link(response, "READ_AS", add("cast", response, dict(site=row["cast"], text="any")))

    for row in facts.get("ranges", []):
        nid = add("interval", row["id"], _without(row, "via", "alternatives"))
        link(symbols[row["owner"]], "BOUNDS", nid)
        link(symbols[row["consumer"]], "CONSUMES_RANGE", nid)
        constraint(nid, [dict(kind="step", site=row["site"], step=row["step"]),
                         dict(kind="comparison", site=row["check"], lowerInclusive=row["lowerInclusive"],
                              upperInclusive=row["upperInclusive"])])
        for i, via in enumerate([row["via"], *row["alternatives"]]):
            link(nid, "PASSES_VIA", add("value_path", f"{row['id']}/{i}", dict(site=via[-1], steps=via)))
    guard = facts.get("guardPairs", {})
    for i, pair in enumerate(guard.get("items", [])):
        nid = g.add("guard_pair", i, **_without(pair, "stages", "tests"))
        constraint(nid, [dict(stage=j, **v) for j, v in enumerate(pair["stages"])])
        member(nid, "CHECKED_AT", "guard_sample", pair["tests"])
    for i, row in enumerate(guard.get("gaps", [])):
        link(scope, "HAS_GAP", g.add("guard_gap", i, **row))

    for test in facts.get("tests", []):
        link(scope, "DECLARES_CASE", add("test_case", test["id"], test))
    calls = {}
    for call in facts.get("calls", []):
        scenario = add("scenario", call["id"], _without(call, "seed", "transfers", "derived"))
        calls[call["id"]] = call
        link("test_case/" + call["test"], "ARRANGES", scenario)
        link(scenario, "EXERCISES", symbols[call["target"]])
    for a in facts.get("assertions", []):
        call = calls[a["call"]]
        assertion = add("assertion", a["id"], _without(a, "fixture", "transfers"))
        link("test_case/" + call["test"], "HAS_ASSERTION", assertion)
        link(assertion, "OBSERVES", "scenario/" + call["id"])
        if a["direct"]:
            obligation = g.add("expectation", a["id"], inputs=call["inputs"], expected=a["expected"])
            link(assertion, "CHECKS", obligation)
            link(obligation, "EXPECTS", symbols[call["target"]])
    test_origins.attach(g, add, symbols, calls, facts.get("assertions", []))
    shared_members.attach(g, add, symbols, facts.get("sharedMembers", []))
    if g.rev == "repo":
        _link_slices(g, facts, plan, symbols)


def _link_slices(g, facts, plan, symbols):
    # Require the actual call target and line. A test of a callee does not
    # exercise effects inside its callers.
    slices = {v["value"]["id"]: key for key, (k, v) in g.vertices.items() if k == "review_slice"}
    for row in plan.get("slices", []):
        candidates = {p["receiver"] for p in facts.get("ports", [])
                      if p["role"] == "argument" and p["receiver"] and
                      "repo/" + location(p["entry"]) == row["ref"]}
        targets = [symbols[fn["id"]] for fn in facts.get("symbols", [])
                   if fn["id"] in candidates and fn["name"] == row["name"]
                   and row["declaration"] == "repo/" + location(fn["declaration"])]
        if len(targets) != 1:
            continue
        g.edge(targets[0], "REACHES_USE", slices[row["id"]])


def checked(conn):
    """Ensure receiver and material evidence belong to one call, test and revision."""
    from .graph_store import execute
    return sorted(execute(conn, """
        MATCH (t:V)-[:ARRANGES]->(s:V)-[:EXERCISES]->(f:V),
              (t)-[:HAS_ASSERTION]->(a:V)-[:OBSERVES]->(s),
              (a)-[:CHECKS]->(o:V)-[:EXPECTS]->(f)
        RETURN DISTINCT t.rev, t.nid, s.nid, f.nid, a.nid, o.nid
    """))


def compare(conn):
    from .graph_store import execute
    return sorted(execute(conn, """
        MATCH (p:V)-[:MAPS_TO]->(r:V)<-[:RECEIVES]-(f:V),
              (r)-[:CONSTRAINED_BY]->(c:V)
        WHERE p.kind = 'port' AND f.kind = 'symbol' AND c.kind = 'constraint'
        RETURN DISTINCT p.rev, p.nid, r.nid, f.nid
    """))


class Index:
    """Use only the restored revision. Ordered lists must not depend on COPY order."""
    def __init__(self, graph):
        self.rev = graph.rev
        self.data = {nid: data for nid, (_, data) in graph.vertices.items()}
        self.by_kind, self.edges = defaultdict(list), defaultdict(list)
        for key, (kind, _) in sorted(graph.vertices.items()):
            self.by_kind[kind].append(key)
        for src, kind, dst in sorted(graph.rels):
            self.edges[src, kind].append(dst)

    def children(self, src, rel):
        return [self.data[node] for node in self.edges[src, rel]]

    def ports(self, typed):
        rows, stats = defaultdict(list), defaultdict(int)
        for nid in self.by_kind["port"]:
            p = self.data[nid]
            stats[p["state"]] += 1
            if nid not in typed or not p["scope"]:
                continue
            target, = self.edges[nid, "MAPS_TO"]
            # A field absent from destructuring is significant only with a real
            # declaration. Never promote a missing peer or dynamic access to loss.
            if not p.get("type"):
                continue
            ref = (p["site"]["file"], tuple(p["scope"]), p["role"], p["field"], p["index"], p["fingerprint"])
            rows[ref].append(dict(p, uses=self.children(target, "HAS_USE"),
                                  effects=self.children(target, "FORWARDS")))
        return rows, dict(total=len(self.by_kind["port"]), typed=len(typed), **stats)

    def requests(self):
        results = []
        for nid in self.by_kind["request"]:
            fields = []
            for sent in self.edges[nid, "DEFINES_PORT"]:
                target, = self.edges[sent, "MAPS_TO"]
                fields.append(dict(self.data[sent], sender=self.children(sent, "CONSTRAINED_BY"),
                                   receiver=self.children(target, "CONSTRAINED_BY"),
                                   uses=self.children(target, "HAS_USE")))
            results.append(dict(self.data[nid], fields=fields, responses=self.children(nid, "HAS_RESPONSE")))
        return results

    def assurance(self, joined):
        evidence = defaultdict(list)
        for _, t, s, fn, a, o in joined:
            test, case, assertion, expectation = (self.data[k] for k in (t, s, a, o))
            require(assertion["direct"] and not test["skipped"] and not assertion["negated"]
                    and expectation["inputs"] == case["inputs"]
                    and expectation["expected"] == assertion["expected"], "テストの入力と検証式が一致しません。")
            evidence[fn].append(dict(test=test["site"], inputs=case["inputs"], matcher=assertion["matcher"],
                                     expected=assertion["expected"], site=assertion["site"]))
        direct = sum(map(len, evidence.values()))
        require(direct == len(self.by_kind["expectation"]), "検証式とテストの対応が不完全です。")
        calls = defaultdict(list)
        for scenario in self.by_kind["scenario"]:
            for target in self.edges[scenario, "EXERCISES"]:
                calls[target].append(self.data[scenario])
        subjects = []
        for key in self.by_kind["symbol"]:
            fn = self.data[key]
            slices = [s["value"] for s in self.children(key, "REACHES_USE")]
            if not (calls[key] or slices or fn["changed"] and fn["name"]):
                continue
            subjects.append(dict(id=fn["id"], name=fn["name"], declaration=fn["declaration"],
                                 calls=len(calls[key]), checks=sorted(evidence[key], key=lambda x: location(x["site"])),
                                 slices=[dict(id=s["id"], ref=s["ref"]) for s in slices]))
        scope = self.data["contract_scope/root"]
        shape = []
        for key in self.by_kind["symbol"]:
            sym = self.data[key]
            if not sym["changed"]:
                continue
            tests = self.children(key, "CHECKED_AT")
            kinds = {t["kind"] for t in tests}
            if not {"array", "properties", "recursion"} <= kinds:
                continue
            parent = "symbol/" + sym["parent"] if sym["parent"] else key
            if parent != key and not any(self.data[p]["receiver"] == sym["id"]
                                         for p in self.edges[parent, "EMITS"] if p.startswith("port/")):
                parent = key
            # The enclosing function is a possible entry, not proof the nested
            # procedure runs for every input.
            owner = self.data[parent]
            shape.append(dict(name=owner["name"] or sym["name"], entry=owner["declaration"],
                              inner=sym["declaration"], conditions=tests, calls=len(calls[parent]),
                              checks=len(evidence[parent]), innerChecks=len(evidence[key])))
        return dict(files=len(scope["testFiles"]), skipped=sum(self.data[t]["skipped"] for t in self.by_kind["test_case"]),
                    unparsed=sum(not f["parsed"] for f in scope["testFiles"]),
                    limitations=scope["limitations"], cases=len(self.by_kind["test_case"]),
                    calls=len(self.by_kind["scenario"]), assertions=len(self.by_kind["assertion"]),
                    direct=direct, subjects=subjects, shapes=shape, run=False)

    def summary(self, joined, stats):
        intervals = [dict(self.data[n], paths=self.children(n,"PASSES_VIA")) for n in self.by_kind["interval"]]
        guards = [dict(self.data[n], stages=self.children(n,"CONSTRAINED_BY"),
                       samples=self.children(n,"CHECKED_AT")) for n in self.by_kind["guard_pair"]]
        return dict(ports=stats, requests=self.requests(), intervals=intervals, guards=guards,
                    limitations=self.children("contract_scope/root","HAS_GAP"), tests=self.assurance(joined))


def collect(conn, graphs):
    rows, joins = compare(conn), checked(conn)
    results, maps, origins = {}, {}, {}
    for rev, graph in graphs.items():
        idx = Index(graph)
        maps[rev], stats = idx.ports({nid for side, nid, _, _ in rows if side == rev})
        results[rev] = idx.summary([row for row in joins if row[0] == rev], stats)
        if idx.data["contract_scope/root"].get("testOrigins"):
            origins[rev] = test_origins.trace(idx)
        if idx.data["contract_scope/root"].get("schema", 0) >= 4:
            tests = results[rev]["tests"]
            tests["dynamic"] = sum(bool(idx.edges[n, "LOADED_VIA"]) for n in idx.by_kind["scenario"])
            tests["derived"] = len(idx.by_kind["derived_test"])
            tests["observations"] = [dict(call=idx.data[n]["site"], target=idx.data[n]["target"], items=idx.children(n,"DERIVED_VALUE"))
                                     for n in idx.by_kind["scenario"] if idx.edges[n, "DERIVED_VALUE"]]
            results[rev]["sharedMembers"] = shared_members.recover(idx)
    if "sharedMembers" in results["repo"]:
        results["sharedChanges"] = shared_members.pairs(results["before"]["sharedMembers"],
                                                       results["repo"]["sharedMembers"])
    if origins:
        results["origins"] = origins
        results["contrasts"] = list(test_origins.contrasts(origins))
    losses = []
    for identity, values in maps["repo"].items():
        old = maps["before"].get(identity, [])
        if len(old) != 1 or len(values) != 1:
            continue
        past, now = old[0], values[0]
        if (now["state"] == "unread" and now["changed"] and past["state"] == "read"
                and past["uses"] and not now["uses"] and not now["effects"]):
            losses.append(dict(before=past, repo=now))
    results["losses"] = losses
    return results
