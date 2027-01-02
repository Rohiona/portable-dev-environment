"""Load the full snapshots and their Git intervals into the worker's open database."""

from collections import Counter
import csv
from dataclasses import dataclass, field
from pathlib import Path

from .core import load, require
from .graph_store import SIDES, execute

_NODES = "id,rev,file,kind,name,lo,hi,start,stop,changed"
_EDGES = "src,dst,rel"
# Empty names and backslashes are data. The scanner excludes literal line breaks.
_CSV = r"""(HEADER=true, DELIM=',', QUOTE='"', ESCAPE='"', NULL_STRINGS=['\n'], IGNORE_ERRORS=false)"""


@dataclass
class _Counts:
    kinds: Counter = field(default_factory=Counter)
    edges: Counter = field(default_factory=Counter)
    changed: Counter = field(default_factory=Counter)
    lines: Counter = field(default_factory=Counter)

    def summary(self):
        return dict(nodes=self.kinds.total(), edges=self.edges.total(),
                    changedNodes=self.changed.total(),
                    files={side: self.kinds[side, "File"] for side in SIDES},
                    changedLines={side: self.lines[side] for side in SIDES})


def _stored(conn):
    counts = _Counts()
    for rev, kind, changed, n, lines, complete in execute(
        conn, "MATCH (v:Ast) RETURN v.rev,v.kind,v.changed,count(*),sum(v.hi-v.lo+1),"
              "count(v.lo+v.hi+v.start+v.stop)"
    ):
        require(rev in SIDES and kind and changed is not None and n == complete,
                "構文木の版、種別、変更フラグ、または位置が不正です。")
        counts.kinds[rev, kind] += n
        if changed:
            counts.changed[rev] += n
        if kind == "Delta":
            counts.lines[rev] += int(lines)
    for rev, rel, n in execute(conn, "MATCH (a:Ast)-[e:Arc]->(:Ast) RETURN a.rev,e.rel,count(*)"):
        counts.edges[rev, rel] = n
    return counts


def summary(conn):
    """Recompute the public totals from the database without any staging files."""
    return _stored(conn).summary()


def _scanner(files):
    counts = _Counts()
    for side in SIDES:
        for table, header in (("nodes", _NODES), ("edges", _EDGES)):
            with open(f"{side}-{table}.csv", "rb") as source:
                require(source.readline(128).rstrip(b"\r\n") == header.encode(),
                        "構文木の CSV 列が一致しません。")
        stats = load(Path(f"{side}-stats.json"))
        require(stats["side"] == side and stats["files"] == len(files[side])
                and stats["kinds"].get("File", 0) == stats["files"]
                and sum(stats["kinds"].values()) == stats["files"] + stats["ast"],
                "構文木の集計とファイル一覧が一致しません。")
        counts.kinds.update({(side, k): n for k, n in stats["kinds"].items()})
        counts.edges.update({(side, k): n for k, n in stats["counts"].items()})
        counts.changed[side] = stats["changedNodes"]
        counts.lines[side] = stats["directLines"]
    return counts


def _ranges(lines):
    """Emit inclusive, maximal Git intervals without copying long runs."""
    start = last = 0
    for line in lines:
        require(type(line) is int and line > last, "構文木の変更行の順序が不正です。")
        if not start or line != last + 1:
            if start:
                yield start, last
            start = line
        last = line
    if start:
        yield start, last


def _metadata(files, spec, counts):
    # Scanner IDs occupy the first two billion slots, one block per revision.
    revs = {"before": 2_000_000_001, "repo": 2_000_000_002}
    index = revs["repo"]
    with (open("git-nodes.csv", "x", encoding="utf8", newline="") as nodes,
          open("git-edges.csv", "x", encoding="utf8", newline="") as edges):
        nodes.write(_NODES + "\n")
        edges.write(_EDGES + "\n")
        emit = csv.writer(nodes, lineterminator="\n").writerow
        link = csv.writer(edges, lineterminator="\n").writerow
        for side, key in (("before", "base"), ("repo", "head")):
            emit([revs[side], side, "", "Revision", spec[key], 0, 0, 0, 0, "false"])
            counts.kinds[side, "Revision"] += 1
            for file_id in files[side].values():
                link([revs[side], file_id, "HAS_FILE"])
            counts.edges[side, "HAS_FILE"] += len(files[side])
        link([revs["before"], revs["repo"], "NEXT"])
        counts.edges["before", "NEXT"] += 1
        for path in sorted(files["before"].keys() & files["repo"].keys()):
            link([files["before"][path], files["repo"][path], "SAME_PATH"])
            counts.edges["before", "SAME_PATH"] += 1
        for item in spec["files"]:
            path = item["path"]
            for side in SIDES:
                require(not item[side] or path in files[side], "変更行に対応するファイルがありません。")
                for start, end in _ranges(item[side]):
                    index += 1
                    emit([index, side, path, "Delta", spec["patch"], start, end, 0, 0, "true"])
                    link([files[side][path], index, "CHANGED_RANGE"])
                    counts.kinds[side, "Delta"] += 1
                    counts.changed[side] += 1
                    counts.edges[side, "CHANGED_RANGE"] += 1


def insert(conn, stage: Path | None, spec: dict):
    """Only the isolated graph worker changes cwd. COPY gets constant relative paths."""
    execute(conn, "CREATE NODE TABLE Ast(id INT64 PRIMARY KEY, rev STRING, file STRING, "
                  "kind STRING, name STRING, lo INT64, hi INT64, start INT64, stop INT64, changed BOOL)")
    execute(conn, "CREATE REL TABLE Arc(FROM Ast TO Ast, rel STRING)")
    if stage is None:
        return _Counts().summary()
    from contextlib import chdir  # Worker runs in the graph runtime (Python 3.11+).
    with chdir(stage):
        files = {side: load(Path(f"{side}-files.json")) for side in SIDES}
        expected = _scanner(files)
        _metadata(files, spec, expected)
        execute(conn, "COPY Ast FROM ['before-nodes.csv','repo-nodes.csv','git-nodes.csv'] " + _CSV)
        execute(conn, "COPY Arc FROM ['before-edges.csv','repo-edges.csv','git-edges.csv'] " + _CSV)
    actual = _stored(conn)
    require(actual == expected, "構文木の種別、関係、または変更件数が保存前と一致しません。")
    # Counts alone cannot detect swapped SAME_PATH or CHANGED_RANGE endpoints.
    for side, path, node in execute(conn, "MATCH (v:Ast) WHERE v.kind='File' RETURN v.rev,v.file,v.id"):
        require(files[side].get(path) == node, "構文木のファイルとノードの対応が一致しません。")
    return actual.summary()
