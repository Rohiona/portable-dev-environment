"""Connect changed object members to the JSX use and affected call sites.

Each version is independent. Only unambiguous, surviving keys with a change
in value and a known pre-existing consumer generate a review question.
"""

from collections import defaultdict

from .core import require


RELATIONS = frozenset(("READS_MEMBER", "USED_IN_JSX", "SHARED_CALLER", "FORWARDED_AT"))


def attach(g, add, symbols, rows):
    for row in rows:
        key = row["id"]
        owner = symbols[row["owner"]]
        field = add("shared_member", key, {k: v for k, v in row.items() if k not in ("callers", "use", "guard")})
        use = add("member_use", key, dict(site=row["use"]))
        g.edge(owner, "USED_IN_JSX", use)
        g.edge(use, "READS_MEMBER", field)
        if row["guard"]:
            condition = add("member_guard", key, dict(site=row["guard"], prop=row["prop"]))
            g.edge(use, "CONSTRAINED_BY", condition)
        for n, site in enumerate(row["changedLines"]):
            point = dict(file=row["site"]["file"], line=site)
            g.edge(field, "CORRESPONDS_TO", add("member_edit", f"{key}/{n}", dict(site=point)))
        for n, caller in enumerate(row["callers"]):
            item = add("jsx_consumer", f"{key}/{n}", {k: v for k, v in caller.items() if k != "via"})
            g.edge(use, "SHARED_CALLER", item)
            # A wrapper can have alternative renders. These are sites, not an
            # assertion that all of them are visited during a single render.
            for i, hop in enumerate(caller["via"]):
                g.edge(item, "FORWARDED_AT", add("jsx_forward", f"{key}/{n}/{i}", dict(site=hop)))


def recover(idx):
    def order(row):
        return row["site"]["file"], row["site"]["start"]

    rows = []
    for owner in idx.by_kind["symbol"]:
        for use in idx.edges[owner, "USED_IN_JSX"]:
            field, = idx.edges[use, "READS_MEMBER"]
            row = idx.data[field]
            require("symbol/" + row["owner"] == owner, "共通設定の利用先が一致しません。")
            lines = [x["site"]["line"] for x in idx.children(field, "CORRESPONDS_TO")]
            require(sorted(lines) == sorted(row["changedLines"]), "共通設定の変更行が一致しません。")
            guards = idx.children(use, "CONSTRAINED_BY")
            callers = []
            for item in idx.edges[use, "SHARED_CALLER"]:
                via = sorted(idx.children(item, "FORWARDED_AT"), key=order)
                callers.append(dict(idx.data[item], via=[v["site"] for v in via]))
            rows.append(dict(row, use=idx.data[use]["site"], guard=guards[0]["site"] if guards else None,
                             callers=sorted(callers, key=order)))
    return sorted(rows, key=order)


def pairs(before, after):
    def groups(rows):
        grouped = defaultdict(list)
        for r in rows:
            grouped[r["site"]["file"],r["object"],r["field"],r["component"],r["prop"]].append(r)
        return grouped

    def refs(row):
        return [c for c in row["callers"] if not c["changed"] and c["certainty"] in ("conditional","explicit")]

    older = groups(before)
    matched = []
    for key, uses in groups(after).items():
        if len(uses) != 1 or len(older[key]) != 1:
            continue
        a, b = older[key][0], uses[0]
        if a["fingerprint"] == b["fingerprint"] or not b["changedLines"]:
            continue
        files = {c["site"]["file"] for c in refs(a)}
        sites = [c["site"] for c in refs(b) if c["site"]["file"] in files]
        if sites and len(b["callers"]) > 1:
            matched.append(dict(before=a["id"], after=b["id"], sites=sites))
    return matched


def ref(s, line=None):
    return f"repo/{s['file']}:{line or s['line']}"


def questions(report, item):
    rows = {r["id"]:r for r in report["repo"].get("sharedMembers", [])}
    for pair in report.get("sharedChanges", []):
        row = rows[pair["after"]]
        name = f"{row['object']}.{row['field']}"
        sites = pair["sites"]
        trigger = f"（{row['prop']} による表示条件あり）" if row["prop"] else ""
        # Show representative locations from different files. The complete
        # caller list stays available in context ID contracts.
        samples = {}
        for site in sites:
            samples.setdefault(site["file"], ref(site))
        evidence = [ref(row["site"], row["changedLines"][0]), ref(row["use"]), *list(samples.values())[:2]]
        yield item(f"{row['component']} の共通設定 {name} の影響範囲",
                   f"{name} を使う要素{trigger}につながる変更行外の呼び出しが"
                   f"{len(samples)}ファイルの{len(sites)}か所にあります。",
                   "既存の利用先にも同じ変更を適用する意図ですか。必要な範囲だけで設定を変えるべきか確認してください。",
                   evidence, "共通設定の影響範囲")


def details(report):
    rows = {r["id"]:r for r in report["repo"].get("sharedMembers", [])}
    for pair in report.get("sharedChanges", []):
        r = rows[pair["after"]]
        yield f"{r['component']}　{r['object']}.{r['field']}　{ref(r['site'], r['changedLines'][0])} → {ref(r['use'])}"
        if r["guard"]:
            yield f"  表示条件　{r['prop'] or '未特定'}　{ref(r['guard'])}"
        for c in r["callers"]:
            label = {"explicit":"明示", "conditional":"値による", "unknown":"転送未解決"}[c["certainty"]]
            via = "、".join(ref(s) for s in c["via"])
            yield f"  {'変更あり' if c['changed'] else '変更行外'}　{ref(c['site'])}　{label}" + (f"　転送候補 {via}" if via else "")
