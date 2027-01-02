"""Whole-snapshot syntax index: prepare before COPY, derive review evidence only after reopen."""

from collections import Counter

from .core import ENGINE, Problem, atomic, digest, load, node_env, require, run_child
from .graph_store import SIDES, execute
from .snapshot import allowed

_LIMITS = {
    "ambiguous_render": "変更前後の表示箇所を一意に対応付けられません",
    "missing_owner": "表示元の関数が未特定です",
    "guard_depth": "表示条件の探索上限",
    "render_depth": "子部品の探索の深さ上限",
    "render_limit": "子部品の探索の件数上限",
    "write_limit": "状態更新の追跡上限",
    "effect_depth": "後続処理の探索の深さ上限",
    "effect_limit": "後続処理の探索の件数上限",
    "search_limit": "全体の探索上限",
}


def scan(root, stage, artifacts, changes):
    """Never enumerate the user's checkout here. Both readers see the same filtered blobs."""
    tree = artifacts.get("tree-id.json")
    meta = artifacts.get("meta.json")
    if tree is None and not any(k in (meta or {}) for k in ("base", "head", "patch_sha256")):
        # A projection of precomputed records can have change ranges only.
        # A real comparison must always go through the manifest check below.
        return None
    require(meta and tree and set(tree) == set(SIDES), "変更前後のファイル一覧がありません。")
    require(all(allowed(path) for rev in SIDES for path in tree[rev]),
            "収録対象外のファイルが構文木の入力に含まれています。")
    require([item["file"] for item in changes] == meta["changed"]
            and digest((root / "diff.patch").read_bytes()) == meta["patch_sha256"],
            "構文木の入力と差分の版が一致しません。")
    files = []
    for change in changes:
        row = dict(path=change["file"], repo=[], before=[])
        for span in change["ranges"]:
            row[span["side"]].extend(range(span["start"], span["end"] + 1))
        files.append(row)
    spec = dict(files=files, base=meta["base"], head=meta["head"], patch=meta["patch_sha256"])
    atomic(stage / "spec.json", dict(spec, root=str(root.resolve())))
    stats = {}
    for side in SIDES:
        try:
            run_child(["node", ENGINE / "whole/scan.cjs", stage, side],
                      cwd=stage, env=node_env(), seconds=180)
        except Problem as exc:
            raise Problem(f"全体の構文木を作成できません（{side}）。{exc}") from exc
        info = load(stage / f"{side}-stats.json")
        # Exclude transient fields such as elapsed time and memory from the sealed plan.
        stats[side] = {k: info[k] for k in ("files", "parsed", "jsonFiles", "ast", "diagnostics",
                                           "calls", "unlinked", "states")}
        stats[side]["resolutionLimits"] = info.get("resolutionLimits", 0)
        require(info["side"] == side and info["files"] == len(tree[side]),
                "構文木のファイル数が一致しません。")
    return dict(spec, stats=stats)


def _verify(conn, tree, changes, meta):
    """Compare identities and exact intervals, not just totals, with the original inventory."""
    revisions = execute(conn, "MATCH (n:Ast) WHERE n.kind='Revision' RETURN n.rev,n.name")
    require(Counter(map(tuple, revisions)) == Counter([("before", meta["base"]), ("repo", meta["head"])]),
            "構文木のコミットが一致しません。")
    files = execute(conn, "MATCH (n:Ast) WHERE n.kind='File' RETURN n.rev,n.file,n.name,n.changed")
    changed = {row["file"] for row in changes}
    require(Counter(map(tuple, files)) == Counter(
        (rev, path, oid, path in changed) for rev in SIDES for path, oid in tree[rev].items()),
        "構文木の対象ファイルと変更の印が一致しません。")
    links = execute(conn, "MATCH (c:V)-[:INDEXES_AST]->(f:Ast) RETURN c.nid,f.rev,f.file")
    require(Counter(map(tuple, links)) == Counter(
        (f"extract/{i}", rev, row["file"]) for i, row in enumerate(changes)
        for rev in SIDES if row["file"] in tree[rev]), "抽出カードと構文木の対応が不完全です。")
    spans = execute(conn, "MATCH (f:Ast)-[e:Arc]->(d:Ast) WHERE e.rel='CHANGED_RANGE' "
                    "RETURN f.rev,f.file,d.rev,d.file,d.lo,d.hi,d.name")
    expected = Counter()
    for row in changes:
        for r in row["ranges"]:
            expected[(r["side"], row["file"], r["side"], row["file"], r["start"], r["end"],
                      meta["patch_sha256"])] += 1
    require(Counter(map(tuple, spans)) == expected, "構文木と Git の変更行が一致しません。")


def collect(conn, root, artifacts, graph, extraction, counts):
    tree = artifacts.get("tree-id.json")
    stats = graph.vertices["whole_scope/root"][1]["stats"]
    if tree is None:
        require(not counts["nodes"] and not stats, "構文木の入力がありません。")
        return None
    from . import whole_paths, whole_report
    from .extraction import change_list
    _verify(conn, tree, change_list(extraction), artifacts["meta.json"])
    index = whole_paths.Index(conn)
    answer = index.review()
    records = whole_report.records(root, tree, index, answer["questions"])
    gaps = []
    for side in SIDES:
        require(stats[side]["files"] == len(tree[side]), "構文木のファイル集計が一致しません。")
        if stats[side].get("resolutionLimits"):
            gaps.append(f"{side}　呼び出し先の探索上限 {stats[side]['resolutionLimits']}件")
        gaps.extend(f"構文解析にエラー　{side}/{path}" for path in stats[side]["diagnostics"])
    for reason, node in answer["cut"]:
        location = index.data[node].ref if node in index.data else "位置未特定"
        gaps.append(f"{_LIMITS.get(reason, reason)}　{location}")
    for entry in answer["needs_trace"]:
        gaps.append(f"後続の編集操作を特定できません　{index.data[entry[1]].ref}")
    return dict(counts=counts, stats=stats, coverage=answer["coverage"], paths=answer["paths"],
                gaps=list(dict.fromkeys(gaps)), records=records)


def questions(report):
    return [row["question"] for row in report["records"]]


def overview(report):
    counts = report["counts"]
    stats = report["stats"]["repo"]
    files = counts["files"]
    return [f"全体の構文木と関連情報　変更前{files['before']}ファイル、変更後{files['repo']}ファイル。"
            f"条件と更新先の問い{len(report['records'])}件、未解決の経路等{len(report['gaps'])}件。",
            f"変更後の呼び出し等{stats['calls']}件中、ローカルの関数本体に直接結び付かないもの"
            f"{stats['unlinked']}件（外部依存等を含む）。詳細は context ID whole。"]


def question_id(plan, topic):
    for i, item in enumerate(plan["questions"], 1):
        if item.get("kind") == "条件と更新先" and item["title"].split()[0] == topic:
            return f"問い{i}"
    raise Problem("この回に指定された更新経路はありません。")


def details(full, topic):
    report = full["graph"].get("whole")
    require(report, "この回に全体の構文木はありません。新規の --graph で利用できます。")
    if topic == "whole":
        lines = overview(report)
        for rev in SIDES:
            s = report["stats"][rev]
            lines.append(f"{rev}　JS・TS {s['parsed']}、JSON {s['jsonFiles']}、"
                         f"構文木の要素 {s['ast']}、状態の参照先が未解決 {s['states']['unresolved']}。")
        counts = report["counts"]
        lines.append(f"全体の索引　ノード {counts['nodes']}、関係 {counts['edges']}。"
                     "変更前の利用実績や実行時の到達を保証しません。")
        for r in report["records"]:
            lines.append(f"{r['id']}　{question_id(full, r['id'])} の根拠は context ID {r['id']}。")
        return "\n".join(lines + report["gaps"])
    question_id(full, topic)
    record = next(r for r in report["records"] if r["id"] == topic)
    lines = [record["question"]["title"], "同じファイルの行番号と版を確認してください。"]
    if not record["oldCallerObserved"]:
        lines.append("旧画面を表示する呼び出し元は未特定。従来使えていたとは断定できません。")
    for item in record["trace"]:
        change = "変更範囲と重なる" if item["changed"] else "変更外"
        lines.append(f"{item['ref']}　{item['kind']}（{change}）\n{item['code']}")
    return "\n".join(lines)
