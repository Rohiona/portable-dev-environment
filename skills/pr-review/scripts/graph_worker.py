"""Isolated native database boundary. Only fixed requests from the local CLI."""

from pathlib import Path
import sys

scripts = Path(__file__).resolve().parent
sys.path[:0] = [str(scripts), str(scripts.parent / ".deps/graph-python")]

from prreview.core import Problem, atomic, load, require
from prreview.graph_projection import project, recover
from prreview import contract_graph, extraction, library_evidence, whole, whole_store
from prreview.graph_queries import collect
from prreview.graph_store import VERSION, SCHEMA, connection, encode, inventory, materialize, restore


def process(mode, database, folder):
    if mode == "verification":
        from prreview.mock_graph import collect as collect_verification
        with connection(database) as conn:
            atomic(folder / "response.json", collect_verification(conn, **load(folder / "request.json")))
        return
    require(mode in ("build", "read"), "未対応のグラフ操作です。")
    if mode == "build":
        data = load(folder / "request.json")
        for side in ("before", "repo"):
            data["facts"].setdefault(side, dict(points=[], routes=[], contracts={}))
        pair = project(data["plan"], data["facts"], data["artifacts"])
        extraction.attach(pair[1], data["changes"], data.get("delivery"))
        if "libraries" in data:
            library_evidence.attach(pair[1], data["libraries"])
        spec = data["whole"]
        pair[1].add("whole_scope", "root", stats=spec["stats"] if spec else {})
        ast_counts = materialize(database, pair, stage=folder if spec else None, spec=spec)
    # All published results come from the closed and reopened file.
    with connection(database) as conn:
        graphs = restore(conn)
        plan, artifacts = recover(graphs["repo"])
        if mode == "build":
            for original in pair:
                stored = graphs[original.rev]
                require(inventory(original) == inventory(stored) and original.rels == stored.rels,
                        "グラフのノードまたは関係が保存前と一致しません。")
            require(encode([plan, artifacts]) == encode([data["plan"], data["artifacts"]]),
                    "グラフから復元した資料の内容または順序が一致しません。")
        def version(g):
            if "contract_scope/root" not in g.vertices:
                return 1
            scope = g.vertices["contract_scope/root"][1]
            return scope.get("schema", 3 if scope.get("testOrigins") else 2)

        versions = {version(g) for g in graphs.values()}
        require(len(versions) == 1 and (mode == "read" or versions == {SCHEMA}),
                "境界解析の保存が未完了です。")
        schema = versions.pop()
        summary = dict(schema=schema, version=VERSION,
                       revisions={rev: inventory(g) for rev, g in graphs.items()},
                       cases=collect(conn, graphs))
        if schema >= 2:
            summary["contracts"] = contract_graph.collect(conn, graphs)
        if schema >= 5:
            summary["extraction"] = extraction.collect(conn, graphs["repo"], plan)
        if schema >= 8:
            counts = whole_store.summary(conn)
            if mode == "build":
                require(counts == ast_counts, "全体グラフの保存前と再読込後の件数が一致しません。")
            report = whole.collect(conn, database.parent, artifacts, graphs["repo"],
                                   summary["extraction"], counts)
            if report is not None:
                summary["whole"] = report
            libs = library_evidence.collect(conn, graphs["repo"], summary["extraction"])
            if libs is not None:
                summary["libraries"] = libs
                library_evidence.present(libs, summary["extraction"])
    atomic(folder / "response.json", dict(plan=plan, artifacts=artifacts, summary=summary))


if __name__ == "__main__":
    mode, db, stage = sys.argv[1:]
    try:
        process(mode, Path(db), Path(stage))
    except ImportError:
        sys.exit(3)
    except Problem as exc:
        atomic(Path(stage) / "error.txt", str(exc))
        sys.exit(2)
