"""One review unit per changed file, derived from a reopened revision graph.

The ledger maps the entire structural inventory to extract IDs or to an
explicit unassigned bucket. Membership means context, never a verdict.
"""

from bisect import bisect_right
from collections import Counter, defaultdict

from . import change_ranges, dry_shapes, nine
from .core import require

RELATIONS = frozenset(("REQUIRES_VIEW", "CHANGE_FILE", "CHANGE_SPAN", "SPAN_ANCHOR", "EXTRACTS"))
KINDS = ("groups", "comparisons", "references", "indexes", "gaps", "packets", "slices")


def _material(kind, nid, data):
    if kind == "review_shape":
        return "dryShapes", "Z" + str(data["value"]["id"])
    if kind == "comparison":
        name = nid.split("/", 1)[1]
        return ("comparisons" if name.startswith("R") else "references", name)
    if kind in ("group", "index"):
        return ("groups" if kind == "group" else "indexes", nid.split("/", 1)[1])
    if kind == "review_gap":
        return "gaps", "U" + str(data["slot"] + 1)
    if kind in ("review_packet", "review_slice"):
        return ("packets" if kind == "review_packet" else "slices", data["value"]["id"])


def attach(g, changes, delivery=None):
    """Tie both sides of the diff to the joint index by path and source position."""
    ordered = sorted((data["slot"], nid, data["value"]) for nid, (kind, data) in g.vertices.items()
                     if kind == "review_file")
    change_ranges.validate([v for _, _, v in ordered], changes)
    require(delivery in (None,"ordered","split"), "資料の提示形式が不明です。")
    common = g.add("extract_scope", "unassigned", id="common", delivery=delivery)
    views = [g.add("review_axis", k, code=k, label=v) for k,v in nine.STORED_LABELS.items()]
    for view in views:
        g.edge(common, "REQUIRES_VIEW", view)
    owners, spans, ranges = {}, {}, defaultdict(list)
    for i, (_, file_id, row) in enumerate(ordered):
        file = row["file"]
        card = g.add("extract", i, id=f"E{i+1}", order=i, file=file)
        owners[file] = card
        g.edge(card, "CHANGE_FILE", file_id)
        for view in views:
            g.edge(card, "REQUIRES_VIEW", view)
        for j, span in enumerate(changes[i]["ranges"]):
            node = g.add("change_span", f"{i}/{j}", order=j, **span)
            g.edge(card, "CHANGE_SPAN", node)
            ranges[span["side"] + "/" + file].append((span["start"], span["end"], node))
    file_nodes = {nid: owners[row["file"]] for _, nid, row in ordered}
    links = defaultdict(set)
    for a, rel, b in g.rels:
        links[a, rel].add(b)
    anchors = {}
    for nid, (kind, data) in g.vertices.items():
        if kind not in ("line", "review_line"):
            continue
        path = data["file"]
        if "/" not in path:
            continue
        file = path.split("/", 1)[1]
        if file not in owners:
            continue
        anchors[nid] = owners[file]
        if path not in spans:
            spans[path] = sorted(ranges[path])
        i = bisect_right(spans[path], (data["line"], float("inf"))) - 1
        if i >= 0 and data["line"] <= spans[path][i][1]:
            g.edge(spans[path][i][2], "SPAN_ANCHOR", nid)

    def at(ids):
        return {anchors[n] for n in ids if n in anchors}

    groups = {}
    for nid, (kind, _) in g.vertices.items():
        if kind == "group":
            sites = {p for row in links[nid, "OWNS"] for p in links[row, "LOCATED_AT"]}
            groups[nid] = at(sites) or at(links[nid, "CITES"])
    for nid, (kind, data) in g.vertices.items():
        if not _material(kind, nid, data):
            continue
        if kind == "group":
            targets = groups[nid]
        elif kind == "comparison":
            targets = at(links[nid, "COMPARES"])
        elif kind == "index":
            targets = at(links["jsx/" + data["root"], "LOCATED_AT"])
        elif kind in ("review_packet", "review_shape"):
            targets = {file_nodes[f] for f in links[nid, "REVIEW_FILE"]}
            if kind == "review_shape":
                require(targets == {owners[s["file"]] for s in data["value"]["sites"] if s["touched"]}
                        and targets, "DRYの比較と変更ファイルの対応が不正です。")
        else:
            targets = at(links[nid, "REVIEW_SITE"])
            if kind == "review_gap" and not targets:
                targets = groups.get("group/" + (data["value"].get("group") or ""), set())
        for owner in targets or [common]:
            g.edge(owner, "EXTRACTS", nid)


def _snip(s, limit=80):
    s = " ".join(str(s).split())
    return s if len(s) <= limit else s[:limit-1] + "…"


def _ranked(rows, limit):
    return [v for _, v in sorted(set(rows))[:limit]]


def _signals(idx, members, file, anchors):
    """Prioritise changed operations and their concrete peers over generic similarity."""
    signals, peers, conditions, names = [], [], [], set()
    flows, outcomes = [], []
    tested = Counter()
    for node in members:
        if node.startswith("group/"):
            group = node.split("/", 1)[1]
            for row in idx.edges[node, "OWNS"]:
                data = idx.data[row]
                if data["tag"] == "other":
                    continue
                places = idx.edges[row, "LOCATED_AT"]
                if not places or places[0] not in anchors:
                    continue
                point = idx.data[places[0]]
                target = _snip(data["target"], 56)
                if not target:
                    continue
                rank = (0 if data["tag"] == "direct" else 1, point["line"], group)
                side = "+" if point["file"].startswith("repo/") else "-"
                signals.append((rank, f"{group} {side}{point['line']} {target}"))
                for dest in idx.edges[row, "SUPPORTS"]:
                    for location in idx.children(dest, "LOCATED_AT"):
                        if location["file"] == point["file"] and location["line"] == point["line"]:
                            continue
                        priority = (location["file"] == point["file"], rank)
                        destination = _snip(idx.data[dest]["target"],40)
                        path = "" if location["file"] == point["file"] else location["file"]
                        flows.append((priority,f"{group} {side}{point['line']} {target} → {destination} {path}:{location['line']}"))
        elif node.startswith("comparison/R"):
            key = node.split("/", 1)[1]
            for loc in idx.children(node, "PAIRS_SITE"):
                if loc["side"] == "repo" and loc["path"] == file:
                    continue
                routes = idx.children(node, "REVIEW_ROUTE")
                if not routes:
                    continue
                paths = [r["value"] for r in routes]
                rank = min((not r.get("primary"), not r.get("owner"), r["rank"]) for r in paths)
                label = _snip(loc["tag"], 32)
                peers.append((rank, f"{key} {label} {loc['side']}/{loc['path']}:{loc['line']}"))
    for source in anchors:
        for nid in idx.anchored[source]:
            kind = nid.split("/", 1)[0]
            data = idx.data[nid]
            if kind == "symbol" and data["name"]:
                names.add(_snip(data["name"], 42))
            elif kind == "scenario":
                for symbol in idx.children(nid,"EXERCISES"):
                    tested[symbol["name"] or symbol["id"]] += 1
            elif kind == "predicate" and data["kind"] == "return":
                point = idx.data[source]
                prefix = "+" if point["file"].startswith("repo/") else "-"
                outcomes.append((point["line"], f"{prefix}{point['line']} {_snip(data['value'])}"))
            elif kind == "predicate" and data["kind"] != "length":
                point = idx.data[source]
                prefix = "+" if point["file"].startswith("repo/") else "-"
                conditions.append((point["line"], f"{prefix}{point['line']} {_snip(data['value'])}"))
    return dict(operations=_ranked(signals, 4), peers=_ranked(peers, 2),
                flows=_ranked(flows, 2), outcomes=_ranked(outcomes, 2),
                tests=[f"{k} に{n}か所から" for k,n in sorted(tested.items())[:4]],
                conditions=_ranked(conditions, 3), names=sorted(names)[:6])


def _tags(names):
    return sorted(names, key=lambda name: (name[0], int(name[1:])))


def collect(conn, g, plan):
    """Build the compact view and drill-down ledger using only stored graph facts."""
    from .contract_graph import Index
    from .graph_store import execute

    idx = Index(g)
    idx.anchored = defaultdict(list)
    for a, rel, b in g.rels:
        if rel == "REVIEW_SITE":
            idx.anchored[b].append(a)

    members = defaultdict(set)
    for owner, nid in execute(conn, "MATCH (e:V)-[:EXTRACTS]->(n:V) RETURN e.nid,n.nid"):
        members[owner].add(nid)
    anchors = defaultdict(set)
    for owner, nid in execute(conn, "MATCH (e:V)-[:CHANGE_SPAN]->(:V)-[:SPAN_ANCHOR]->(a:V) RETURN e.nid,a.nid"):
        anchors[owner].add(nid)
    material = {k: _material(kind, k, value) for k, (kind, value) in g.vertices.items()}
    material = {k:v for k,v in material.items() if v}
    require(set().union(*members.values()) == set(material) and len(set(material.values())) == len(material),
            "抽出の対応表に欠落または番号の重複があります。")
    cards, catalog, changes = [], {}, []
    # Original schema 5/6 runs do not contain this optional pass. Rebuild them byte-for-byte.
    shapes = "dryShapes" in plan.get("impact", {})
    kinds = KINDS + ("dryShapes",) if shapes else KINDS
    order = sorted(idx.by_kind["extract"], key=lambda n:idx.data[n]["order"])
    common, = idx.by_kind["extract_scope"]
    schema = idx.data.get("contract_scope/root", {}).get("schema")
    if idx.by_kind["review_axis"] or schema in nine.BY_SCHEMA:
        require(schema in nine.BY_SCHEMA, "グラフの観点の版が不明です。")
        labels = nine.BY_SCHEMA[schema]
        for owner in order + [common]:
            rows = idx.children(owner, "REQUIRES_VIEW")
            require(len(rows) == len(labels) and {r["code"]: r["label"] for r in rows} == labels,
                    f"グラフの必須{len(labels)}観点が一致しません。")
    require(set(members) <= set(order) | {common} and not members[common].intersection(
        set().union(*(members[n] for n in order))), "参照先の割り当てが不正です。")
    for n in order + [common]:
        info = idx.data[n]
        assigned = defaultdict(list)
        gaps = Counter()
        for nid in members[n]:
            kind, key = material[nid]
            assigned[kind].append(key)
            if kind == "gaps":
                gaps[idx.data[nid]["value"]["reason"].strip()] += 1
        catalog[info["id"]] = {k:_tags(assigned[k]) for k in kinds}
        reasons = sorted(gaps.items(), key=lambda item:(-item[1], item[0]))
        if n == common:
            shared = reasons
            continue
        file, = idx.children(n, "CHANGE_FILE")
        require(file["value"]["file"] == info["file"], "抽出とファイルが一致しません。")
        ranges = sorted(idx.children(n, "CHANGE_SPAN"), key=lambda r:r["order"])
        changes.append(dict(file=info["file"], ranges=[{k:v for k,v in r.items() if k!="order"} for r in ranges]))
        refs = [f"{r['side']}/{info['file']}:{r['sampleLine']}" for r in ranges]
        cards.append(dict(id=info["id"], file=info["file"], refs=refs, ranges=changes[-1]["ranges"],
                          counts={k:len(assigned[k]) for k in kinds}, gaps=reasons,
                          **_signals(idx, members[n], info["file"], anchors[n])))
        if assigned["dryShapes"]:
            groups = [idx.data[m]["value"] for m in members[n] if material[m][0] == "dryShapes"]
            cards[-1]["dryShapes"] = dry_shapes.card_lines(groups, info["file"])
    change_ranges.validate(plan.get("files", []), changes)
    counts = Counter(kind for kind, key in material.values())
    coverage = dict(files=len(cards), added=sum(f["added"] for f in plan.get("files", [])),
                    deleted=sum(f["deleted"] for f in plan.get("files", [])),
                    **{k:counts[k] for k in kinds}, questions=len(plan["questions"]),
                    unassigned=len(members[common]))
    ex = dict(cards=cards, coverage=coverage, common=shared, ledger=catalog)
    if idx.data[common].get("delivery"):
        ex["delivery"] = idx.data[common]["delivery"]
    return ex


def change_list(ex):
    return [dict(file=c["file"], ranges=c["ranges"]) for c in ex["cards"]]


def finalize(ex, questions):
    """Append links to the original check IDs after all graph queries have run."""
    ex["coverage"]["questions"] = len(questions)
    owners = {row["file"]:row["id"] for row in ex["cards"]}
    links = defaultdict(list)
    refs = []
    for ix, q in enumerate(questions, 1):
        anchors = [s.get("ref") for s in q.get("sites", []) if isinstance(s,dict)]
        anchors += list(q.get("peers", [])) + [q.get("declaration")]
        names = {s.rsplit(":", 1)[0].removeprefix("repo/").removeprefix("before/")
                 for s in anchors if isinstance(s, str)}
        ids = {owners[name] for name in names if name in owners}
        if not ids:
            text = q.get("fact","") + "\n" + "\n".join(q.get("trail", []))
            ids = {key for name,key in owners.items() if name + ":" in text}
        refs.append(ix)
        for key in ids or ["common"]:
            links[key].append(ix)
    for card in ex["cards"]:
        card["questions"] = links[card["id"]]
    ex["commonQuestions"] = links["common"]
    require(sorted(set(x for values in links.values() for x in values)) == refs,
            "機械の問いと抽出結果の対応が不完全です。")


def validate(plan):
    ex = plan["extraction"]
    cards, totals = ex["cards"], ex["coverage"]
    require([row["id"] for row in cards] == [f"E{i+1}" for i in range(totals["files"])],
            "抽出カードの順序か件数が不正です。")
    change_ranges.validate(plan.get("files", []), change_list(ex))
    ids = {i for c in cards for i in c["questions"]} | set(ex["commonQuestions"])
    require(totals["questions"] == len(plan["questions"]) and
            ids == set(range(1, len(plan["questions"])+1)), "抽出と機械の問いが一致しません。")
    for field in ("added","deleted"):
        require(totals[field] == sum(f[field] for f in plan.get("files", [])),
                "抽出と差分の行数が一致しません。")


def _compact(ids):
    """Compress only genuinely adjacent numeric IDs, retaining zero padding."""
    if not ids:
        return "なし"
    out = []
    start = last = ids[0]
    for nxt in ids[1:] + [None]:
        if not nxt or nxt[0] != last[0] or int(nxt[1:]) != int(last[1:])+1:
            out.append(start if start == last else start+"〜"+last)
            start = nxt
        last = nxt
    return "、".join(out)


def _reasons(rows, n):
    shown = [f"{_snip(label,50)} {count}件" for label,count in rows[:n]]
    if len(rows)>n:
        shown.append(f"ほか{len(rows)-n}種類")
    return "、".join(shown)


def describe(run, info, plan):
    ex = plan["extraction"]
    count = ex["coverage"]
    comparison = "JSX比較" if "dryShapes" in count else "比較"
    lines = [f"{run.name}　{info.get('project','')}　{info['title']}",
             f"対象 {info['base'][:9]} → {info['head'][:9]}　LadybugDB {plan['graph']['version']}",
             "抽出 {files}件（+{added} / -{deleted}）　機械の問い{questions}件。".format(**count),
             "根拠の保存　影響{groups}組、{label}{comparisons}組、参考{references}組、"
             "未解決の記録{gaps}件。".format(label=comparison, **count),
             "全カードと全問を扱い、原文や詳細は必要なものだけ開いてください。"
             "判断できないものは未確認に残します。",
             f"context {run.name} ledger で割り当てを確認。元の差分は P番号、影響は G番号、比較は I・R番号。"]
    if nine.enabled(plan):
        lines.append(f"各カードと各問いに{len(nine.labels(plan))}観点を提出します。合計{count['viewCount']}欄。概要は前提の確認だけです。")
    if "dryShapes" in count:
        lines.append(f"DRYの構文比較 {count['dryShapes']}組。全箇所は context {run.name} dry で確認できます。")
    if "evidenceSteps" in plan:
        packets = plan["evidenceSteps"]
        lines.append(f"根拠の事前確認 {sum(len(p['items']) for p in packets)}件（{len(packets)}回）。"
                     "K番号を順に確認してから担当の判定に進みます。")
    if ex.get("delivery") == "ordered":
        lines.append(f"順送り。pr-review brief {run.name} で現在の項目を取得。受理すると次の1件が届きます。")
    if count["unassigned"]:
        lines.append(f"ファイルへの割り当て未確定 {count['unassigned']}件。"
                     + _reasons(ex["common"], 5))
    if ex["commonQuestions"]:
        lines.append("共通　"+"、".join(f"問い{i}" for i in ex["commonQuestions"]))
    if info.get("excluded"):
        lines.append(f"対象外ファイルあり。context {run.name} inventory を確認してください。")
    if (plan.get("guide") or {}).get("missing"):
        lines.append("対象版にない規約資料があります。")
    lines += plan["graph"]["summary"]
    return "\n".join(lines+plan["warnings"])


def text(ex, topic):
    rows = ex["cards"]
    if topic != "extract":
        rows = [c for c in rows if c["id"] == topic]
        require(rows, "その抽出番号はありません。")
    output = []
    for c in rows:
        counts = c["counts"]
        header = f"{c['id']}　{c['file']}"
        if c["questions"]:
            header += "　" + "・".join(f"問い{i}" for i in c["questions"])
        block = [header]
        for r in c["ranges"]:
            mark = "+" if r["side"] == "repo" else "-"
            end = f"–{r['end']}" if r["end"]!=r["start"] else ""
            sample = f" 抜粋{r['sampleLine']}行" if end else ""
            block.append(f"  {mark}{r['start']}{end}{sample}　{r['sample']}")
        if not c["ranges"]:
            block.append("  行単位の変更を取得できません。ファイルの移動や収録範囲を確認してください。")
        for label, field in (("処理","names"), ("受け渡し","operations"), ("接続","flows"), ("条件","conditions"),
                             ("戻り値","outcomes"), ("テスト内の参照","tests"), ("比較候補","peers")):
            if c[field]:
                block.append("  "+label+"　"+" ｜ ".join(c[field]))
        if c.get("libraries"):
            from . import library_evidence
            block.extend(library_evidence.card_text(c["libraries"]))
        if c.get("dryShapes"):
            block.append("  F・DRY　同じ規則を別々に直す必要があるかを両側から確認。"
                         "共通処理の利用や偶然の一致も含みます。全箇所は context ID dry。")
            block.extend("  " + line for line in c["dryShapes"])
        comparison = "JSX比較" if "dryShapes" in counts else "比較"
        block.append("  影響{groups}組・{label}{comparisons}組・参考{references}組・未解決{gaps}件"
                     .format(label=comparison, **counts))
        if c["gaps"]:
            block.append("  "+_reasons(c["gaps"],3))
        if not counts["groups"] and not counts["comparisons"] and not c.get("dryShapes"):
            block.append("  構造の対応なし。抜粋だけで判断できない場合は変更範囲の原文を確認。")
        output.append("\n".join(block))
    return "\n\n".join(output) or "抽出対象なし"


def ledger_text(full):
    ex = full["extraction"]
    lines = ["抽出の対応表。重複する参照は複数のカードに載ります。照合済みの意味は含みません。"]
    for key, fields in ex["ledger"].items():
        header = "割り当て未確定" if key == "common" else key
        lines.append(header+"　"+" ｜ ".join(_compact(ids) for ids in fields.values() if ids))
    lines.extend(dry_shapes.details(full["impact"]))
    for i, gap in enumerate(full["impact"].get("gaps", []),1):
        lines.append(f"U{i}　{gap.get('group') or '共通'}　{gap.get('ref') or ''}　{gap['reason']}")
    return "\n".join(lines)


def legacy_index(run, full, topic):
    impact = full["impact"]
    if topic == "impact":
        return "\n".join(["影響範囲の参照用目次。個別の提出は不要です。"]+
                         [f"{g['id']}　{g['text'].splitlines()[0]}" for g in impact["groups"]])
    from . import jsx_index
    index = impact.get("jsx")
    if not index:
        return "比較目次なし"
    return "\n".join(jsx_index.context(run,index,topic, reference_only=True))
