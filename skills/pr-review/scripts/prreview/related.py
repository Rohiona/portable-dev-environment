"""Numbered, source-backed supplements. Keep the original patch and the full index."""

from collections import defaultdict
import re

from . import batch
from .core import require
from .snapshot import allowed

# Excerpts are optional. Long definitions stay addressable by their original span.
MAX_DEFINITION = 16
MAX_LINKS = 4096
LABELS = {"definition": "定義", "usage": "利用", "peer": "確認先"}
REF = re.compile(r"(?:repo/)?([^:\n]+):([1-9]\d{0,8})(?:-([1-9]\d{0,8}))?")


def packet_lines(packet, text):
    """Map numbered new-side lines to a packet. Ignore deletions and unnumbered text."""
    paths = set(packet["files"])
    result = defaultdict(set)
    name = None
    for row in text.split("\n"):
        if row.startswith("===== "):
            name = row[6:] if row[6:] in paths else None
        elif name and (m := re.match(r"^[ +] *([1-9]\d{0,8}) ", row)):
            result[name].add(int(m[1]))
    return result


def build(root, plan, links):
    """Associate each edge with the packet that introduced it. No source text is persisted."""
    files = defaultdict(list)
    seen = {}
    for packet in plan["packets"]:
        pid = packet["id"]
        for path in packet["files"]:
            files[path].append(pid)
        seen[pid] = packet_lines(packet, (root / "packets" / (pid + ".txt")).read_text())

    def owner(file, line):
        ids = files.get(file, [])
        return next((p for p in ids if line in seen[p].get(file, ())), ids[0] if ids else None)

    result = []
    for edge in links:
        if pid := owner(edge["file"], edge["line"]):
            result.append(dict(edge, packet=pid))
    # Some typed property references are already resolved by the question
    # detectors. Keep those locations too, even if there was no call expression.
    for q in plan["questions"]:
        sites = [
            REF.fullmatch(str(s.get("ref", ""))) for s in q.get("sites", []) if isinstance(s, dict)
        ]
        primary = next((s for s in sites if s and owner(s[1], int(s[2]))), None)
        if not primary:
            continue
        file, line = primary[1], int(primary[2])
        for ref in q.get("peers", []):
            m = REF.fullmatch(ref) if isinstance(ref, str) else None
            if not m or not allowed(m[1]) or not m[1].endswith((".ts", ".tsx", ".mts", ".cts")):
                continue
            if len(result) >= MAX_LINKS:
                plan["warnings"].append(
                    "関連箇所の追加が上限に達しました。問いの根拠を確認してください。"
                )
                return result
            at = int(m[2])
            result.append(
                dict(
                    file=file,
                    line=line,
                    kind="peer",
                    path=m[1],
                    start=at,
                    end=at,
                    anchor=at,
                    packet=owner(file, line),
                )
            )
    return result


def selected(plan, part):
    paths = {p["id"]: set(p["files"]) for p in plan["packets"]}
    require(part is None or part in paths, "指定の差分の束がありません。")
    edges = plan.get("related", [])
    require(isinstance(edges, list) and len(edges) <= MAX_LINKS, "関連箇所の記録が不正です。")
    for e in edges:
        require(
            isinstance(e, dict)
            and e.get("kind") in LABELS
            and e.get("file") in paths.get(e.get("packet"), set())
            and isinstance(e.get("path"), str)
            and allowed(e["path"])
            and e["path"].endswith((".ts", ".tsx", ".mts", ".cts"))
            and all(
                type(e.get(k)) is int and 1 <= e[k] <= 999_999_999
                for k in ("line", "start", "end", "anchor")
            )
            and e["start"] <= e["anchor"] <= e["end"],
            "関連箇所の参照が不正です。",
        )
        if part is None or e["packet"] == part:
            yield e


def index(plan, part=None):
    grouped = defaultdict(set)
    for e in selected(plan, part):
        grouped[e["path"], e["start"], e["end"], e["kind"]].add(
            f"{e['packet']} {e['file']}:{e['line']}"
        )
    return (
        "\n".join(
            f"{LABELS[k]} repo/{path}:{a}-{b} ← " + "、".join(sorted(v))
            for (path, a, b, k), v in sorted(grouped.items())
        )
        or "関連箇所の索引はありません。"
    )


def _runs(nums):
    start = last = None
    for n in sorted(nums):
        if last is None or n != last + 1:
            if start is not None:
                yield start, last
            start = n
        last = n
    if start is not None:
        yield start, last


def _location_ranges(edges, count, visible):
    """Remove lines already in this view, including when anchors overlap."""
    ranges = defaultdict(set)
    for e in edges:
        at = e["anchor"]
        if at > count or (e["kind"] != "peer" and e["end"] > count):
            raise ValueError
        if e["kind"] == "peer":
            a, b = max(1, at - 2), min(count, at + 3)
        else:
            a, b = e["start"], min(e["end"], e["start"] + MAX_DEFINITION - 1)
        for n in range(a, b + 1):
            if n not in visible:
                ranges[n].add(e["kind"])
    for a, b in _runs(ranges):
        kinds = set().union(*(ranges[n] for n in range(a, b + 1)))
        yield a, b, kinds


def excerpts(run, plan, part=None):
    """Re-read through the same link, size and sensitive-data checks as batch."""
    grouped = defaultdict(list)
    for e in selected(plan, part):
        grouped[e["path"]].append(e)
    if not grouped:
        return [], []
    visible = defaultdict(set)
    for p in plan["packets"]:
        if part is not None and p["id"] != part:
            continue
        text = (run / "input/packets" / (p["id"] + ".txt")).read_text()
        for path, nums in packet_lines(p, text).items():
            visible[path].update(nums)
    chunks, warnings = [], []
    size = scanned = 0
    with batch._input(run) as root:
        for path, edges in sorted(grouped.items()):
            name = "repo/" + path
            try:
                data = batch._content(root, name)
                scanned += len(data)
                if scanned > batch.MAX_TREE:
                    warnings.append("読み取り上限です。残りの関連箇所は索引から確認してください。")
                    break
                rows = data.decode("utf8").split("\n")[:-1]
                for a, b, kinds in _location_ranges(edges, len(rows), visible[path]):
                    for start in range(a, b + 1, MAX_DEFINITION):
                        end = min(b, start + MAX_DEFINITION - 1)
                        kind = "・".join(LABELS[k] for k in sorted(kinds))
                        head = f"===== {name}:{start}-{end} （{kind}）"
                        text = "\n".join(
                            [head, *(f"{i} {rows[i - 1]}" for i in range(start, end + 1))]
                        )
                        size += len(text.encode())
                        if size > batch.MAX_OUTPUT:
                            warnings.append(
                                "抜粋の上限です。残りの関連箇所は索引から確認してください。"
                            )
                            return chunks, warnings
                        rank = 0 if "peer" in kinds else 1 if "usage" in kinds else 2
                        chunks.append((rank, name, start, text))
            except (OSError, UnicodeError, ValueError):
                warnings.append(name + " の関連箇所を検証できません。")
    return chunks, warnings


def cost(text):
    return sum(3 if c.isascii() else 11 for c in text)


def preview(run, plan, part=None, budget=1400):
    """Offer short, diverse excerpts. The caller can always request the full index."""
    chunks, warnings = excerpts(run, plan, part)
    if not chunks and not warnings:
        return ""
    command = f"pr-review related {run.name}" + (f" {part}" if part else "")
    order = sorted(chunks, key=lambda x: (x[0], len(x[3]), x[1], x[2]))
    first, rest, files = [], [], set()
    for chunk in order:
        (rest if chunk[1] in files else first).append(chunk[3])
        files.add(chunk[1])
    note = f"関連コードの抜粋（差分と重なる行を除く）。全箇所と元の範囲は {command} --index"
    if warnings:
        note += f"。取得できない範囲があります。{command} で確認してください。"
    left = 10 * budget - cost(note) - 160
    out = []
    for text in first + rest:
        n = cost(text) + 3
        if n <= left:
            out.append(text)
            left -= n
    if not out and not warnings:
        return ""
    return f"{note}（{len(out)}/{len(chunks)}区間）\n" + "\n".join(out)


def detail(run, plan, part=None):
    chunks, warnings = excerpts(run, plan, part)
    rows = ["注意　" + s for s in warnings] + [x[3] for x in chunks]
    if not rows:
        return "差分以外の抜粋はありません。既存の回に索引がなければ batch で確認してください。"
    return "抜粋は1区間16行以内。長い定義の全範囲は --index で確認できます。\n" + "\n".join(rows)
