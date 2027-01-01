"""Test-side changes and the distinction between a fixture and a production input."""

from collections import defaultdict

from .core import require

RELATIONS = frozenset(("DERIVED_VALUE", "LOADED_VIA", "TEST_ORIGIN", "FIXTURE_VALUE", "RETURNS_FIELD",
                       "CALLER_VALUE", "READS_CATALOG", "TRANSLATED_BY"))


def attach(g, add, symbols, calls, assertions):
    def positions(src, row):
        # The joint index is stored only on repo. Link using the original AST
        # span's position, never an approximate match to a line or a name.
        if g.rev == "repo":
            for pos in row.get("transfers", []):
                g.edge(src, "CORRESPONDS_TO", f"transfer/{pos}")

    for call in calls.values():
        cursor = "scenario/" + call["id"]
        for i, obs in enumerate(call.get("derived", [])):
            key = f"{call['id']}/{i}"
            g.edge(cursor, "DERIVED_VALUE", add("derived_test", key, obs))
        for i, step in enumerate(call.get("modulePath", [])):
            site = add("module_step", f"{call['id']}/{i}", dict(site=step, step=i))
            g.edge(cursor, "LOADED_VIA", site)
            cursor = site
        if call.get("modulePath"):
            g.edge(cursor, "LOADED_VIA", symbols[call["target"]])
        if "seed" not in call:
            continue
        entry = add("test_origin", call["id"], call["seed"])
        g.edge("scenario/" + call["id"], "TEST_ORIGIN", entry)
        positions(entry, call)
    for assertion in assertions:
        aid = assertion["id"]
        node = "assertion/" + aid
        positions(node, assertion)
        field = assertion.get("fixture")
        if not field:
            continue
        target = symbols[calls[assertion["call"]]["target"]]
        port = f"parameter/{target}/{field['index']}"
        fixed = add("fixture", aid, dict(site=field["source"], value=field["value"]))
        returned = add("field_return", aid, dict(site=field["returned"], field=field["field"],
                       parameter=field["parameter"], index=field["index"], conditions=field["conditions"]))
        g.edge(node, "FIXTURE_VALUE", fixed)
        g.edge(fixed, "MAPS_TO", port)
        g.edge(fixed, "RETURNS_FIELD", returned)
        g.edge(returned, "CORRESPONDS_TO", port)
        for i, arg in enumerate(field["production"]):
            slot = f"{aid}/{i}"
            actual = add("caller_input", slot, {k: v for k, v in arg.items() if k != "lookup"})
            g.edge(returned, "CALLER_VALUE", actual)
            g.edge(actual, "MAPS_TO", port)
            lookup = arg.get("lookup")
            if lookup:
                translator = add("translation", slot, dict(site=lookup.get("hook"),
                                 key=lookup["key"], namespace=lookup["namespace"]))
                g.edge(actual, "TRANSLATED_BY", translator)
                for j, catalog in enumerate(lookup.get("catalogs", [])):
                    row = dict(language=catalog["language"], imported=catalog["site"],
                               site=catalog.get("resource"))
                    g.edge(translator, "READS_CATALOG", add("catalog_entry", f"{slot}/{j}", row))


def _fixture(idx, fixed, symbol):
    returned, = idx.edges[fixed, "RETURNS_FIELD"]
    result = dict(idx.data[returned], source=idx.data[fixed]["site"],
                  value=idx.data[fixed]["value"], production=[])
    port = f"parameter/{symbol}/{result['index']}"
    require(idx.edges[fixed, "MAPS_TO"] == idx.edges[returned, "CORRESPONDS_TO"] == [port],
            "テストの固定値と返却元の引数が一致しません。")
    for key in idx.edges[returned, "CALLER_VALUE"]:
        require(idx.edges[key, "MAPS_TO"] == [port], "利用先の引数が一致しません。")
        arg = dict(idx.data[key])
        for lookup in idx.edges[key, "TRANSLATED_BY"]:
            arg["lookup"] = dict(idx.data[lookup], catalogs=idx.children(lookup, "READS_CATALOG"))
        result["production"].append(arg)
    return result


def trace(idx):
    """Recover touched test expressions from same-revision relationships only."""
    owners = {node: group.split("/", 1)[1] for group in idx.by_kind["group"]
              for node in idx.edges[group, "OWNS"]}
    assertions = defaultdict(list)
    for aid in idx.by_kind["assertion"]:
        scenario, = idx.edges[aid, "OBSERVES"]
        assertions[scenario].append(aid)
    result = []
    for test in idx.by_kind["test_case"]:
        for scenario in idx.edges[test, "ARRANGES"]:
            if not idx.edges[scenario, "TEST_ORIGIN"]:
                continue
            seed, = idx.edges[scenario, "TEST_ORIGIN"]
            symbol, = idx.edges[scenario, "EXERCISES"]
            record, fn, case = idx.data[test], idx.data[symbol], idx.data[scenario]
            row = dict(test=record["site"], title=record["title"], skipped=record["skipped"],
                       call=case["site"], name=fn["name"], declaration=fn["declaration"],
                       implementationChanged=fn["changed"], inputs=case["inputs"],
                       seed=idx.data[seed], assertions=[])
            if idx.edges[scenario, "DERIVED_VALUE"]:
                row["derived"] = idx.children(scenario, "DERIVED_VALUE")
            if case.get("modulePath"):
                cursor = scenario
                for i, step in enumerate(case["modulePath"]):
                    cursor, = idx.edges[cursor, "LOADED_VIA"]
                    require(idx.data[cursor] == dict(site=step, step=i), "読込元の経路が一致しません。")
                require(idx.edges[cursor, "LOADED_VIA"] == [symbol], "読込先が実装に一致しません。")
                row["modulePath"] = case["modulePath"]
            transfers = list(idx.edges[seed, "CORRESPONDS_TO"])
            for key in assertions[scenario]:
                require(key in idx.edges[test, "HAS_ASSERTION"], "検証式が別のテストを参照しています。")
                item = idx.data[key]
                item = {k: v for k, v in item.items() if k not in ("id", "call", "transfers")}
                for fixed in idx.edges[key, "FIXTURE_VALUE"]:
                    require(item["linked"] and not record["skipped"], "固定値を照合できない検証式です。")
                    item["fixture"] = _fixture(idx, fixed, symbol)
                row["assertions"].append(item)
                transfers.extend(idx.edges[key, "CORRESPONDS_TO"])
            row["groups"] = sorted({owners[key] for key in transfers if key in owners})
            result.append(row)
    return sorted(result, key=lambda row: (row["call"]["file"], row["call"]["start"]))


def contrasts(origins):
    """Only pair unique tests. No link from a fixture assertion to a production guarantee."""
    def collect(rows):
        pairs = defaultdict(list)
        for r in rows:
            for a in r["assertions"]:
                f = a.get("fixture")
                if not f or not a["changed"] or not r["name"]:
                    continue
                identity = (r["test"]["file"], r["title"], r["name"], r["declaration"]["file"],
                            f["index"], f["field"], a["matcher"])
                pairs[identity].append((r, a, f))
        return pairs

    prior = collect(origins["before"])
    for identity, peers in collect(origins["repo"]).items():
        if len(peers) != 1 or len(prior[identity]) != 1:
            continue
        row, a, current = peers[0]
        _, was, old = prior[identity][0]
        if old["value"] == current["value"]:
            continue
        sources = [u for u in current["production"] if u.get("lookup")]
        if not sources:
            continue
        yield dict(name=row["name"], groups=row["groups"], before=was["site"], assertion=a["site"],
                   declaration=row["declaration"], previous=old["value"], fixture=current, sources=sources)
