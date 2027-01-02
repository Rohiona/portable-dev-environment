"""Ladybug I/O for one private before/after pair. No repository code or free-form queries."""

from collections import defaultdict
from contextlib import contextmanager
import csv
import json
import os
from pathlib import Path
import re
import tempfile

from .core import ENGINE, digest, require
from .graph_projection import Graph, RELATIONS, MAX_RELATIONSHIPS

VERSION = "0.24.1"
SCHEMA = 8
SIDES = ("before", "repo")


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def execute(conn, sql, **values):
    result = conn.execute(sql, values)
    try:
        return result.get_all()
    finally:
        result.close()


def statement(name):
    require(name in ("detect", "paths", "trace"), "未対応のグラフ検索です。")
    return (ENGINE / "graph" / (name + ".cypher")).read_text(encoding="utf8")


@contextmanager
def connection(file, *, read_only=True):
    import ladybug
    require(ladybug.__version__ == VERSION, "LadybugDB のバージョンが異なります。")
    require(not file.is_symlink() and (file.is_file() if read_only else not file.exists()),
            "グラフの保存先が不正です。")
    with ladybug.Database(file, read_only=read_only, buffer_pool_size=256 * 1024**2,
                          max_num_threads=2) as database, ladybug.Connection(database) as conn:
        execute(conn, f"CALL var_length_extend_max_depth={MAX_RELATIONSHIPS}")
        yield conn


def _bulk(conn, table, rows):
    # The worker owns the temporary directory; only constant table names enter COPY.
    require((table in ("V", "INDEXES_AST", "CALL_AT") or table in RELATIONS) and re.fullmatch("[A-Z_]+", table),
            "グラフの表名が不正です。")
    filename = table + ".csv"
    with open(filename, "x", encoding="utf8", newline="") as output:
        csv.writer(output, lineterminator="\n").writerows(rows)
    execute(conn, f"""COPY `{table}` FROM '{filename}' (HEADER=false, ESCAPE='"')""")


def _flags(kind, data):
    touched = ((kind == "decision" and data["touched"]) or
               (kind == "step" and data["at"]["changed"]))
    complete = kind != "call" or all(x is not None for x in data["outputs"])
    return bool(touched), complete


def materialize(file, graphs, *, stage=None, spec=None):
    """Create a new graph only. No concurrent writers or in-place schema updates."""
    graphs = tuple(graphs)
    require(tuple(g.rev for g in graphs) == SIDES, "新旧のグラフの版が不正です。")
    from . import whole_store
    vertices = []
    edges = defaultdict(list)
    for graph in graphs:
        pk = {}
        for nid, (kind, detail) in sorted(graph.vertices.items()):
            pk[nid] = len(vertices)
            vertices.append((pk[nid], graph.rev, nid, kind, encode(detail), *_flags(kind, detail)))
        for start, rel, end in sorted(graph.rels):
            require(rel in RELATIONS and start in pk and end in pk, "グラフの接続先が不正です。")
            edges[rel].append((pk[start], pk[end]))
    file = file.absolute()
    # Native COPY receives a fixed relative path, even when TMPDIR contains quotes.
    previous = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="review-graph-") as folder:
        try:
            os.chdir(folder)
            with connection(file, read_only=False) as conn:
                execute(conn, "CREATE NODE TABLE V(pk INT64, rev STRING, nid STRING, kind STRING, "
                              "detail STRING, changed BOOL, complete BOOL, PRIMARY KEY(pk))")
                if vertices:
                    _bulk(conn, "V", vertices)
                for rel in sorted(RELATIONS):
                    require(re.fullmatch("[A-Z_]+", rel), "グラフの関係名が不正です。")
                    execute(conn, f"CREATE REL TABLE `{rel}`(FROM V TO V)")
                    if edges[rel]:
                        _bulk(conn, rel, edges[rel])
                stored = whole_store.insert(conn, stage, spec or {})
                execute(conn, "CREATE REL TABLE INDEXES_AST(FROM V TO Ast)")
                # Connect each existing review card to its snapshot file(s) on either side.
                paths = {v["file"]: pk[nid] for nid, (kind, v) in graphs[1].vertices.items()
                         if kind == "extract"}
                rows = [(paths[name], node_id) for name, node_id in execute(
                    conn, "MATCH (n:Ast) WHERE n.kind='File' RETURN n.file,n.id") if name in paths]
                if rows:
                    _bulk(conn, "INDEXES_AST", rows)
                if "library_scope/root" in graphs[1].vertices:
                    from .library_evidence import bind_calls
                    bind_calls(conn, graphs[1], pk)
                execute(conn, "CHECKPOINT")
                return stored
        finally:
            os.chdir(previous)


def restore(conn):
    """Re-read both revisions and validate the properties used for traversal."""
    graphs = {k: Graph(k) for k in SIDES}
    for rev, nid, kind, payload, changed, complete in execute(
        conn, "MATCH (n:V) RETURN n.rev,n.nid,n.kind,n.detail,n.changed,n.complete"
    ):
        require(rev in graphs and nid not in graphs[rev].vertices, "グラフのノードが重複しています。")
        value = json.loads(payload)
        require((changed, complete) == _flags(kind, value), "グラフの条件と原本が一致しません。")
        graphs[rev].vertices[nid] = kind, value
    for rev, src, rel, dst, other in execute(
        conn, "MATCH (a:V)-[e]->(b:V) RETURN a.rev,a.nid,label(e),b.nid,b.rev"
    ):
        require(rev == other and rev in graphs and rel in RELATIONS, "版をまたぐ関係を検出しました。")
        graph = graphs[rev]
        require(src in graph.vertices and dst in graph.vertices and (src, rel, dst) not in graph.rels,
                "グラフ内の関係の対応が不正です。")
        graph.rels.add((src, rel, dst))
    return graphs


def inventory(graph):
    """Logical identity avoids treating native page allocation as a change in evidence."""
    nodes = [(k, kind, data) for k, (kind, data) in sorted(graph.vertices.items())]
    edges = sorted(graph.rels)
    return dict(nodes=len(nodes), edges=len(edges),
                content=digest(canonical([nodes, edges]).encode()))
