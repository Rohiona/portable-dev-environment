"""Materialize the selected internal evidence of a reopened graph, in card order."""

from collections import defaultdict
import posixpath
import re

from . import dry_shapes, extraction, jsx_index
from .core import require


def _local(card, signal):
    """Only the leading, machine-written coordinate is a location."""
    m = re.match(r"^(?:G[0-9]+ )?([+-])([1-9][0-9]*) ", signal)
    if m:
        yield f"{'repo' if m[1] == '+' else 'before'}/{card['file']}:{m[2]}"


def _flows(impact, card):
    # The compact card omits the destination path for a same-file use. Recover
    # it from an actual SUPPORTS edge; a path-looking literal is not a link.
    wanted = set(card.get("flows", []))
    result = defaultdict(list)
    if wanted:
        rows = {r["pos"]: r for r in impact.get("rows", [])}
        for link in impact.get("also", []):
            a, b = rows[link["a"]], rows[link["b"]]
            source, line = a["at"].rsplit(":", 1)
            side, path = source.split("/", 1)
            if path != card["file"]:
                continue
            dest, end = b["at"].rsplit(":", 1)
            point = ("+" if side == "repo" else "-") + line
            start = extraction._snip(a["target"], 56)
            target = extraction._snip(b["target"], 40)
            signal = f"{a['group']} {point} {start} → {target} {'' if source == dest else dest}:{end}"
            if signal in wanted:
                result[signal].append(b["at"])
    return result


def _symbols(full, card):
    """Bind declarations by file and changed line, and test calls by their origin."""
    refs = defaultdict(list)
    contracts = full.get("graph", {}).get("contracts", {})

    def touched(site):
        return site["file"] == card["file"] and any(
            span["side"] == "repo" and span["start"] <= site["line"] <= span["end"]
            for span in card["ranges"])

    def ref(site):
        return f"repo/{site['file']}:{site['line']}"

    for row in contracts.get("repo", {}).get("tests", {}).get("subjects", []):
        if touched(row["declaration"]):
            refs["names", extraction._snip(row["name"], 42)].append(ref(row["declaration"]))
    for row in contracts.get("origins", {}).get("repo", []):
        if touched(row["call"]):
            points = refs["tests", row["name"]]
            points.extend([ref(row["call"]), ref(row["declaration"])])
            points.extend(ref(a["site"]) for a in row["assertions"])
    return refs


def _peers(impact, card):
    wanted = {s.split(" ", 1)[0] for s in card.get("peers", [])}
    jsx = impact.get("jsx", {})
    for pair in jsx.get("comparisons", []):
        if pair["id"] not in wanted:
            continue
        refs = []
        for key in ("a", "b"):
            node = jsx["nodes"][pair[key]]
            ref = jsx_index.location(node)
            if node.get("openEndLine", 0) > node["line"]:
                ref += "-" + str(node["openEndLine"])
            refs.append(ref)
        yield pair["id"], refs


def groups(full, card, excerpt):
    """Each part keeps its original signal even if no source text is available."""
    impact = full.get("impact", {})
    result = []

    def quote(label, refs):
        lines = [label]
        for ref in dict.fromkeys(refs):
            lines.append(f"{ref}　{excerpt(ref) or '原文未確認'}")
        return "\n".join(lines)

    flows = _flows(impact, card)
    symbols = _symbols(full, card)
    parts = []
    for field, label in (("operations", "処理"), ("flows", "受け渡し"), ("names", "名前"), ("tests", "テストの参照")):
        for item in card.get(field, []):
            if field in ("operations", "flows"):
                refs = list(_local(card, item))
                if field == "flows":
                    refs.extend(flows[item])
            else:
                name = item.rsplit(" に", 1)[0] if field == "tests" else item
                refs = symbols[field, name]
            parts.append(quote(f"{label}　{item}", refs))
    if parts:
        result.append(("flow", "処理と値の受け渡し", parts))

    parts = [quote(f"{label}　{item}", _local(card, item))
             for field, label in (("conditions", "条件"), ("outcomes", "戻り値"))
             for item in card.get(field, [])]
    if parts:
        result.append(("decision", "条件と戻り値", parts))

    peers = dict(_peers(impact, card))
    parts = [quote(item, peers.get(item.split(" ", 1)[0], [])) for item in card.get("peers", [])]
    if parts:
        result.append(("peer", "類似処理の比較", parts))

    # A compact DRY card names just one peer. Use the complete set on disk.
    ids = full["extraction"]["ledger"][card["id"]].get("dryShapes", [])
    shapes = {"Z" + str(g["id"]): g for g in impact.get("dryShapes", [])}
    require(len(ids) == len(set(ids)) and set(ids) == {
        key for key, g in shapes.items() if any(s["file"] == card["file"] and s["touched"] for s in g["sites"])
    }, "DRYの根拠とカードへの割り当てが一致しません。")
    for key in ids:
        group = shapes[key]
        parts = []
        # Preserve every location, but avoid repeating the same surrounding
        # source dozens of times for a common expression in unchanged files.
        peers = defaultdict(list)
        for site in group["sites"]:
            label = "変更" if site["touched"] else "既存"
            column = f"（{site['column']}列）" if "column" in site else ""
            text = dry_shapes._snippet(site, group)
            if not site["touched"] and site.get("snippet"):
                peers[text, site.get("domain"), site.get("def")].append(site)
            else:
                parts.append(quote(f"{label}{column}　{text}", [dry_shapes._ref(site)]))
        for (text, _, _), sites in peers.items():
            summary = f"既存の同一抜粋 {len(sites)}箇所　{text}"
            parts.append(quote(summary, [dry_shapes._ref(sites[0])]))
            if len(sites) > 1:
                prefix = posixpath.commonpath([s["file"] for s in sites])
                if any(s["file"] == prefix for s in sites):
                    prefix = posixpath.dirname(prefix)
                base = "repo/" + (prefix + "/" if prefix else "")
                rest = [dry_shapes._ref(s, column=True).removeprefix(base) for s in sites[1:]]
                # Keep a concrete example even when an extensive list spans packets.
                batch = []
                for ref in rest:
                    if batch and len("、".join([*batch,ref])) > 900:
                        parts.append(summary+"\n同じ抜粋　"+base+"　"+"、".join(batch))
                        batch = []
                    batch.append(ref)
                parts.append(summary+"\n同じ抜粋　"+base+"　"+"、".join(batch))
        result.append(("dry", dry_shapes._header(group), parts))
    return result
