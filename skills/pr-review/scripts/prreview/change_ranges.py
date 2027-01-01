"""Index numbered changes on both revisions, retaining one source sample per run."""

from .axes import LOCATION
from .core import Problem, require

SAMPLE_LIMIT = 120


def _priority(text):
    if not text:
        return 0
    if not text.strip(" \t{}[](),;."):
        return 1
    if text.startswith(("//", "/*", "*", "#", "--", "<!--", "{/*")):
        return 2
    if text.startswith(("import ", "from ", "type ", "interface ")):
        return 3
    if text.startswith(("return ", "if (", "case ", "export ", "throw ", "expect(")) and len(text)>10:
        return 5
    return 4


def _runs(display):
    # A change on the other side does not advance this side's line number.
    runs = []
    last = {}
    for line in display.split("\n"):
        if not line.startswith(("+", "-")):
            continue
        match = LOCATION.match(line)
        require(match, "変更行の行番号を読み取れません。")
        side = "repo" if match[1] == "+" else "before"
        try:
            number = int(match[2])
        except ValueError as exc:
            raise Problem("変更行の行番号が無効です。") from exc
        text = line[match.end():].strip()[:SAMPLE_LIMIT].rstrip()
        run = last.get(side)
        if run is None or number != run["end"] + 1:
            run = dict(side=side, start=number, end=number, sampleLine=number, sample=text)
            runs.append(run)
            last[side] = run
        else:
            run["end"] = number
            if _priority(text) > _priority(run["sample"]):
                run.update(sampleLine=number, sample=text)
    return runs


def ranges(files):
    """Consume prepare.numbered's display rows, which retain deletion line numbers."""
    changes, plan_files = [], []
    for path, added, deleted, _, display in files:
        plan_files.append(dict(file=path, added=added, deleted=deleted))
        changes.append(dict(file=path, ranges=_runs(display)))
    validate(plan_files, changes)
    return changes


def validate(plan_files, changes):
    """Check file order, maximal nonoverlapping runs and exact per-side totals."""
    require(isinstance(plan_files, list) and isinstance(changes, list)
            and len(plan_files) == len(changes), "変更範囲のファイル数が差分と一致しません。")
    seen = set()
    for file, row in zip(plan_files, changes, strict=True):
        require(isinstance(file, dict) and isinstance(row, dict)
                and isinstance(row.get("ranges"), list), "変更範囲の形式が無効です。")
        path = file.get("file")
        require(isinstance(path, str) and path and path not in seen and path == row.get("file"),
                "変更範囲のファイル名が重複しているか、差分と一致しません。")
        seen.add(path)
        counts = dict(repo=0, before=0)
        ends = dict(repo=-1, before=-1)
        for run in row["ranges"]:
            require(isinstance(run, dict) and run.get("side") in ("repo", "before")
                    and all(type(run.get(k)) is int for k in ("start", "end", "sampleLine")),
                    "変更範囲の版または行番号が無効です。")
            side, start, end = run["side"], run["start"], run["end"]
            require(ends[side] + 1 < start <= run["sampleLine"] <= end,
                    "変更範囲に重複、分割、または不正な行番号があります。")
            sample = run.get("sample")
            require(isinstance(sample, str) and len(sample) <= SAMPLE_LIMIT
                    and sample == sample.strip() and "\n" not in sample and "\r" not in sample,
                    "変更範囲の抜粋が無効です。")
            ends[side] = end
            counts[side] += end - start + 1
        require(all(type(file.get(k)) is int for k in ("added", "deleted"))
                and (counts["repo"], counts["before"]) == (file["added"], file["deleted"]),
                "変更範囲の行数が差分と一致しません。")
