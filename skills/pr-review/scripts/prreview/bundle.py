"""Lossless packets for a reviewer. A read never marks an analysis as complete."""

import re
from . import prepare, related
from .core import ROOT, atomic, digest, json_text, load, require
from .snapshot import allowed, SENSITIVE

BUDGET = 9000


def split_pages(text, budget):
    """Approximate size only. Consume complete lines, splitting a long line losslessly."""
    require(1000 <= budget <= 24000, "--budget は1000〜24000で指定してください。")
    limit = budget * 10
    pages = []
    start = after_newline = units = at_break = 0
    for i, ch in enumerate(text):
        # Heuristic for mixed Japanese, TS and numbers, not a billable token count.
        cost = 3 if ch.isascii() else 11
        if units + cost > limit:
            if after_newline > start and at_break >= limit // 2:
                cut = after_newline
                units -= at_break
            else:
                cut = i
                units = 0
            pages.append(text[start:cut])
            start = cut
        units += cost
        if ch == "\n":
            after_newline = i + 1
            at_break = units
    pages.append(text[start:])
    return pages


def display(pages, command, number, budget):
    require(1 <= number <= len(pages), f"ページは1〜{len(pages)}で指定してください。")
    tag = f"{number}/{len(pages)}"
    continuation = ""
    if number < len(pages):
        continuation = f"　続きは {command} --page {number + 1} --budget {budget}"
    header = f"【資料 {tag}】{continuation}"
    return header + "\n" + pages[number - 1] + f"\n【資料ここまで {tag}】" + continuation


def shared(run, plan):
    root = run / "input"
    topics = ["overview"]
    if "extraction" in plan:
        if "graph" in plan:
            from .graph import check_plan

            check_plan(run, plan)
    else:
        if "graph" in plan:
            topics.append("graph")
        if plan.get("impact", {}).get("jsx"):
            topics.append("index")
    if plan.get("guide"):
        topics.append("guide")
    topics.append("claims")
    blocks = []
    for topic in topics:
        content = prepare.context_text(run, topic, plan)
        if topic == "guide":
            hints = []
            for f in plan["guide"]["related"]:
                path = root / "repo" / f
                if (
                    allowed(f)
                    and path.resolve().is_relative_to((root / "repo").resolve())
                    and path.is_file()
                ):
                    hints.append(f"repo/{f}  {len(path.read_text(encoding='utf8').splitlines())}行")
            if hints:
                content += "\n関連資料の長さ（必要なものは batch で取得）\n" + "\n".join(hints)
        blocks.append((topic, content))
    return blocks


def format_text(plan=None):
    name = "extract-submit.md" if plan and "extraction" in plan else "submit.md"
    if plan and plan.get("extraction",{}).get("delivery") == "ordered":
        name = "ordered-submit.md"
    from . import nine
    base = (ROOT.parent / "references" / name).read_text(encoding="utf8").strip()
    if plan and "evidenceVersion" in plan:
        from . import evidence_steps
        base = evidence_steps.GUIDE + "\n\n" + base
    return base + ("\n\n" + nine.guide(plan) if plan and nine.enabled(plan) else "")


def join(blocks):
    return "\n\n".join("===== " + topic + " =====\n" + content for topic, content in blocks)


def compact_claims(claims):
    """Factor out a repeated source/heading; keep every numbered statement verbatim."""
    text = []
    for claim in claims:
        match = re.match(r"^［[^\n］]*］", claim["text"])
        title = match[0] if match else ""
        key = (claim["src"], title)
        if not text or text[-1][0] != key:
            text.append((key, []))
        text[-1][1].append((claim["n"], claim["text"][len(title):]))
    lines = []
    for (src, title), rows in text:
        if len(rows) == 1:
            lines.append(f"{rows[0][0]}. {src}　{title}{rows[0][1]}")
        else:
            lines.append(f"■ {src}　{title}".rstrip())
            lines.extend(f"{n}. {body}" for n, body in rows)
    return "\n".join(lines)


def compact_packet(text):
    # Only the fixed gutter inside real hunks may change. The first fragment
    # after a 12k split could be part of a code line, so leave it untouched.
    out = []
    hunk = False
    for line in text.split("\n"):
        if line.startswith("===== "):
            hunk = False
        elif prepare.HUNK.match(line):
            hunk = True
        elif hunk:
            line = re.sub(r"^([+ -]) +([1-9]\d*) ", r"\1\2 ", line)
        out.append(line)
    return "\n".join(out)


def compact(plan, blocks):
    result = []
    for topic, text in blocks:
        before = text
        if topic == "claims" and plan["claims"]:
            text = compact_claims(plan["claims"])
        elif topic == "guide":
            text = re.sub(r"(?m)^ {1,3}([1-9]\d{0,2}) ", r"\1 ", text)
        elif re.fullmatch("P[0-9]+", topic):
            text = compact_packet(text)
        result.append((topic, text if related.cost(text) <= related.cost(before) else before))
    return result


def with_preview(run, plan, blocks, budget, part=None):
    """Fit excerpts within saved space and never increase the original page count."""
    if "related" not in plan:
        return blocks
    before = join(blocks)
    original_pages = len(split_pages(before, budget))
    small = compact(plan, blocks)
    after = join(small)
    if len(split_pages(after, budget)) > original_pages:
        return blocks
    if not plan["related"] or not any(re.fullmatch(r"P[0-9]+", k) for k, _ in blocks):
        return small
    spare = (related.cost(before) - related.cost(after)) // 10
    # A packet worker has no shared guide or submission example to compress.
    # Keep that worker's optional context below six percent of its own packet.
    limit = min(480, related.cost(after) * 6 // 1000) if part else min(1400, spare * 3 // 4)
    if limit < 130:
        return small
    excerpt = related.preview(run, plan, part, limit)
    if excerpt:
        addition = [*small[:-1], ("related", excerpt), small[-1]]
        expanded = join(addition)
        fits = part is not None or related.cost(expanded) <= related.cost(before)
        if fits and len(split_pages(expanded, budget)) <= original_pages:
            return addition
    return small


def initial(run, budget=BUDGET):
    plan = load(run / "input/plan.json")
    blocks = shared(run, plan)
    if "extraction" in plan:
        for topic in ("questions", "extract"):
            blocks.append((topic, prepare.context_text(run, topic, plan)))
        blocks.append(("format", format_text(plan)))
        return compact(plan, blocks)
    for topic in ["units", "questions", *(p["id"] for p in plan["packets"])]:
        blocks.append((topic, prepare.context_text(run, topic, plan)))
    if "impact" in plan:
        blocks.append(("impact", prepare.context_text(run, "impact", plan)))
    blocks.append(("format", format_text()))
    return with_preview(run, plan, blocks, budget)


def brief(run, number=1, budget=BUDGET):
    text = join(initial(run, budget))
    return display(split_pages(text, budget), "pr-review brief " + run.name, number, budget)


def related_page(run, part, index, number, budget):
    plan = load(run / "input/plan.json")
    if "extraction" in plan:
        from .graph import expand

        plan = expand(run)
    cmd = "pr-review related " + run.name + (" " + part if part else "")
    if index:
        cmd += " --index"
        value = related.index(plan, part)
    else:
        value = related.detail(run, plan, part)
    return display(split_pages(value, budget), cmd, number, budget)


def batch_page(run, *, request=None, reuse=None, number=1, budget=BUDGET):
    from .batch import collect

    directory = run / "batch-requests"
    require(not directory.is_symlink(), "一括取得の保存先にリンクは使えません。")
    if reuse is not None:
        require(request is None and re.fullmatch(r"[a-f0-9]{24}", reuse), "無効な取得番号です。")
        path = directory / (reuse + ".json")
        require(path.is_file() and not path.is_symlink(), "この回の取得番号が見つかりません。")
        request = load(path)
    require(isinstance(request, dict), "一括取得の指定はJSONオブジェクトにしてください。")
    data = json_text(request)
    require(not SENSITIVE.search(data.encode()), "機密値の可能性があるため一括取得を中止しました。")
    require(1 <= number and 1000 <= budget <= 24000, "ページ番号または概算量を確認してください。")
    rows, warnings = collect(run, request)
    text = "\n".join([*("注意　" + warning for warning in warnings), *rows]) or "該当なし"
    # A changed result (including a search timeout) must never shift later pages silently.
    key = digest(data.encode() + b"\0" + text.encode())[:24]
    require(
        reuse is None or key == reuse,
        "資料または取得結果が変わりました。元の指定で先頭から確認してください。",
    )
    pages = split_pages(text, budget)
    result = display(pages, f"pr-review batch {run.name} --reuse {key}", number, budget)
    # Only the request is retained across pages. No code or derived search results are copied.
    if reuse is None and len(pages) > 1:
        atomic(directory / (key + ".json"), data)
    return result
