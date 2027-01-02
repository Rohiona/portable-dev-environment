"""Keep the existing review plan, append only graph-derived questions, and seal the database."""

import os
from pathlib import Path
import sys
import tempfile

from . import contract_report, extraction, nine, whole
from .core import ROOT, Problem, atomic, digest, load, node_env, require, run_child
from .graph_store import SCHEMA, encode

DB = "review.lbdb"
ARTIFACTS = ("meta.json", "tree-id.json", "inventory.json", "builds.json", "ci.json",
             "architecture.json", "dry.json")
SETUP = "LadybugDB を使えません。references/graph-setup.md に沿って専用の依存と Python を確認してください。"


def _artifacts(root):
    return {name: load(root / name) for name in ARTIFACTS if (root / name).is_file()}


def _invoke(root, data=None, *, verification=None, project_root=None):
    deps = ROOT.parent / ".deps"
    env = node_env()
    runtime = Path(os.environ.get("PR_REVIEW_GRAPH_PYTHON", sys.executable))
    require(runtime.is_absolute() and runtime.is_file() and
            (deps / "graph-python/ladybug/__init__.py").is_file(), SETUP)
    ssl = deps / "openssl3"
    if sys.platform == "darwin" and all((ssl / file).is_file() for file in
                                        ("libssl.3.dylib", "libcrypto.3.dylib")):
        env["DYLD_LIBRARY_PATH"] = str(ssl)
    with tempfile.TemporaryDirectory(prefix="review-db-") as tmp:
        stage = Path(tmp)
        mode = "read" if data is None else "build"
        if verification is not None:
            mode = "verification"
            atomic(stage / "request.json", verification)
        elif data is not None:
            spec = whole.scan(root, stage, data["artifacts"], data["changes"])
            if spec and project_root is not None:
                from . import library_evidence
                data["libraries"] = library_evidence.prepare(project_root, stage, spec)
            atomic(stage / "request.json", encode(dict(data, whole=spec)))
        try:
            run_child([runtime, "-I", "-B", "-S", ROOT / "graph_worker.py", mode,
                       (root / DB).absolute(), stage], env=env, cwd=stage, seconds=180)
        except (Problem, OSError) as exc:
            if (stage / "error.txt").is_file():
                raise Problem((stage / "error.txt").read_text(encoding="utf8")) from exc
            raise Problem(f"グラフの{'作成' if data else '復元'}に失敗しました。{exc} {SETUP}") from exc
        result = load(stage / "response.json")
    if verification is not None:
        return result
    require(encode(result["artifacts"]) == encode(_artifacts(root)), "グラフと入力の解析資料が一致しません。")
    full = _plan(result["plan"], result["summary"])
    if "evidenceVersion" in full:
        from . import evidence_steps
        evidence_steps.build(root, result["artifacts"]["tree-id.json"], full)
    return full


def _plan(plan, summary):
    def ref(site):
        return f"repo/{site['file']}:{site['line']}"

    for row in summary["cases"]["repo"]["questions"]:
        e = row["evidence"]
        refs = [ref(e[k]["site"]) for k in ("consumer", "producer", "source")]
        groups = " / ".join("・".join(g) or "組なし" for g in row["groups"])
        trail = [f"利用側 {refs[0]}　生成側 {refs[1]}　入力 {refs[2]}"]
        if e["transfer"]:
            trail.append("経路　" + " → ".join(ref(step["at"]) for step in e["transfer"]))
        indexes = sorted({p[-1].split("/", 1)[1] for p in row["paths"]})
        if indexes:
            trail.append("比較目次　" + "・".join(indexes))
        plan["questions"].append(dict(kind="共通入力", title="同じ入力に対する分岐の重複　" + groups,
                                      fact=e["relation"], ask=e["ask"], trail=trail,
                                      sites=[dict(ref=r) for r in refs], focus=True))
    if "contracts" in summary:
        plan["questions"].extend(contract_report.questions(summary["contracts"]))
    if "whole" in summary:
        plan["questions"].extend(whole.questions(summary["whole"]))
    if summary.get("extraction") is not None:
        extraction.finalize(summary["extraction"], plan["questions"])
        plan["extraction"] = summary["extraction"]
    plan["graph"] = summary
    if nine.enabled(plan):
        nine.prepare(plan)
    return plan


def compact(plan):
    """Only the working set belongs in plan.json. Full structural data lives in Ladybug."""
    if "extraction" not in plan:
        return plan
    result = {name:value for name,value in plan.items()
              if name not in {"impact","graph","related","units","notes","slices","extraction"}}
    result["graph"] = {k:plan["graph"][k] for k in ("version","schema","revisions")}
    result["graph"]["summary"] = describe(plan["graph"])
    result["extraction"] = {k:v for k,v in plan["extraction"].items() if k != "ledger"}
    return result


def build(root, plan, facts, changes=None, delivery=None, *, project_root=None):
    if reason := plan["impact"].get("warning"):
        raise Problem(f"影響範囲の解析が未完了です。グラフは作成できません。{reason}")
    return compact(_invoke(root, dict(plan=plan, facts=facts, changes=changes or [], delivery=delivery,
                                      artifacts=_artifacts(root)), project_root=project_root))


def file_digest(path):
    # The full AST can be substantially larger than the compact review plan.
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_file(run, info):
    db = run / "input" / DB
    require(db.is_file() and not db.is_symlink() and file_digest(db) == info.get("graph_sha256"),
            "解析グラフが見つからないか、保存時から変わっています。")


def check_plan(run, plan):
    info = load(run / "source.json")
    check_file(run, info)
    expected = info.get("artifacts", {}).get("plan.json")
    path = run / "input/plan.json"
    require(not path.is_symlink() and (not expected or digest(path.read_bytes()) == expected),
            "入力の解析記録が変わっています。")
    if "extraction" in plan:
        require(plan.get("graph", {}).get("schema") in (5, 6, 7, SCHEMA), "抽出形式が一致しません。")
        extraction.validate(plan)
        if nine.enabled(plan):
            nine.validate_plan(plan)


def expand(run):
    """Recover detail on explicit demand. No backfilling or updating old sessions."""
    root = run / "input"
    plan = load(root / "plan.json")
    require(plan.get("graph", {}).get("schema") in (1, 2, 3, 4, 5, 6, 7, SCHEMA),
            "対応するグラフがありません。start --graph で準備してください。")
    check_plan(run, plan)
    result = _invoke(root)
    require(encode(compact(result)) == encode(plan), "グラフから再生成した資料と問いが一致しません。")
    if "extraction" in result and result.get("files"):
        from . import change_ranges, prepare
        patch = (root / "diff.patch").read_text(encoding="utf8")
        changes = change_ranges.ranges(prepare.numbered(patch, load(root / "meta.json")["changed"]))
        require(changes == extraction.change_list(result["extraction"]),
                "グラフの変更範囲と元の差分が一致しません。")
    return result


def verify(run):
    return expand(run)["graph"]


def describe(summary):
    require(summary, "この回にはグラフがありません。start --graph で準備してください。")
    if "summary" in summary:
        return list(summary["summary"])
    messages = [f"LadybugDB {summary['version']}　変更前と変更後を分けて保存"]
    for rev, title in (("before", "変更前"), ("repo", "変更後")):
        inv = summary["revisions"][rev]
        case = summary["cases"][rev]
        c = case["counts"]
        messages.append(f"{title}　ノード{inv['nodes']}件・関係{inv['edges']}件。"
                        f"複数の値で分かれる判定{c['multi']}件、変更対象{c['changed']}件、"
                        f"うち入力元を追跡できた判定{c['traceable']}件。")
    case = summary["cases"]["repo"]
    c = case["counts"]
    messages.append(f"共通入力の分岐の問い{c['flow']}件。選択肢が重なる{c['overlap']}組のうち"
                    f"入力元の一致を確認できたのは{c['origin']}組。特定できない組は問題なしと扱わない。")
    if "contracts" in summary:
        reports = summary["contracts"]
        messages.extend(contract_report.summary(reports))
        messages.extend(contract_report.supplements(reports["repo"]))
        messages.append("制約とテストの根拠は context ID contracts。")
    if "whole" in summary:
        messages.extend(whole.overview(summary["whole"]))
    if "libraries" in summary:
        from . import library_evidence
        messages.append(library_evidence.overview(summary["libraries"]))
    return messages
