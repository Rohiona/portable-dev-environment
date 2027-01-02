"""Build numbered changes, explicit coverage and focused reading packets for the chat."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import re
import shutil
import sys
import tempfile
import uuid

from .core import (
    ROOT,
    ENGINE,
    RUNS,
    Problem,
    atomic,
    digest,
    load,
    lock,
    node_env,
    require,
    run_child,
    stamp,
)
from .snapshot import resolve_source, snapshot, allowed, inventory_overview, inventory_report, project_folder
from . import axes, jsx_index, slicing, projects, store_docs, related, builds, ci, structure, dry, __version__

PART = re.compile(r"(?m)^diff --git ")
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
TS = (".ts", ".tsx", ".mts", ".cts")
CHUNK = 12000


def numbered(patch, paths, *, collect_diff=None):
    # Use Git's old and new names rather than parsing a possibly ambiguous space in a path.
    parts = PART.split(patch)[1:]
    require(len(parts) == len(paths), "差分のファイル数と対象数が違います。保存を中止しました。")
    files = []
    for f, d in zip(paths, parts, strict=True):
        header, _, content = d.partition("\n")
        require(header.rstrip() == f"a/{f} b/{f}", "差分の順序を確認できません。")
        old = new = None
        added = deleted = 0
        machine = ["===== " + f]
        display = []
        hunks = []
        for line in content.split("\n"):
            m = HUNK.match(line)
            if m:
                old, new = map(int, m.groups())
                machine.append("…")
                display.append(line)
                if collect_diff is not None:
                    hunks.append(dict(header=line, lines=[]))
                continue
            if old is None or not line or line[0] not in "+- ":
                continue
            tag = line[0]
            if collect_diff is not None:
                row = dict(t=tag, s=line[1:])
                if tag != "+":
                    row["o"] = old
                if tag != "-":
                    row["n"] = new
                hunks[-1]["lines"].append(row)
            if tag == "-":
                deleted += 1
                machine.append("     - " + line[1:])
                display.append(f"-{old:5} {line[1:]}")
            else:
                added += tag == "+"
                machine.append(f"{new:4} {tag} {line[1:]}")
                display.append(f"{tag}{new:5} {line[1:]}")
            old += tag != "+"
            new += tag != "-"
        if collect_diff is not None:
            collect_diff.append(dict(path=f, hunks=hunks, additions=added, deletions=deleted))
        if not display:
            display = ["[空のファイル、モード変更、または本文を表示できない差分]"]
        files.append((f, added, deleted, "\n".join(machine), "\n".join(display)))
    return files


def chunks(s):
    while len(s) > CHUNK:
        i = s.rfind("\n", 0, CHUNK)
        end = CHUNK if i < 1 else i + 1
        yield s[:end]
        s = s[end:]
    if s:
        yield s


def node_json(module, argv, dirs):
    cmd = ["node", str(ENGINE / module), *map(str, argv)]
    return json.loads(run_child(cmd, env=node_env(DIRS=",".join(dirs)), cwd=ENGINE, seconds=65))


def terraform_json(root):
    # Local grammar only. No provider or project code runs in the worker.
    cmd = [sys.executable, "-I", "-B", str(ROOT / "prreview/tf_worker.py"), str(root.resolve())]
    return json.loads(run_child(cmd, cwd=ROOT, env=node_env(), seconds=25))


def large_diff(root, files):
    return len(files) > 180 or (root / "diff.txt").stat().st_size > 1_500_000


def machine(root, files, project=""):
    repo = root / "repo"
    dirs = sorted(
        {
            p.parts[0] if len(p.parts) > 1 else "."
            for p in (Path(f[0]) for f in files)
            if p.suffix in TS and not any(ch in p.parts[0] for ch in ",\n")
        }
    )
    dirs = sorted(set(dirs) | {k for k in ("src", "lambda", "plugins") if (repo / k).is_dir()})
    workspace = projects.workspace(project, repo)
    if "." in dirs or workspace:
        # Use all source folders exactly once.
        dirs = ["."]
    dirs = dirs or ["src"]
    problems = []
    # Very large changes always retain complete file packets, even without AST hints.
    large = large_diff(root, files)
    work = {"claims": ("parts/claims.cjs", [root / "desc.md", root / "diff.txt"])}
    if not large and any(f[0].endswith(TS) for f in files):
        work.update(
            parts=("parts/parts2.cjs", [repo, root / "diff.txt", "--observations", root / "before"]),
            guards=("parts/ts-guards.cjs", [repo, root / "diff.txt", root / "before"]),
            questions=("ask2/ask2.cjs", [repo, root / "diff.txt", "--json"]),
        )
        if workspace:
            work["Firestore"] = ("parts/firestore.cjs", [repo, root / "diff.txt"])
    elif large:
        problems.append(
            "変更量が大きいため関数の分割と機械の問いは省略。差分の束を順に確認してください。"
        )
    if not large and sum(f[0].endswith(".json") for f in files) >= 2:
        work["translations"] = (
            "parts/translation-observations.cjs", [repo, root / "before", root / "diff.txt"]
        )
    results = {}
    with ThreadPoolExecutor(3) as pool:
        jobs = {k: pool.submit(node_json, m, args, dirs) for k, (m, args) in work.items()}
        if not large and any(f[0].endswith(".tf") for f in files):
            jobs["Terraform"] = pool.submit(terraform_json, root)
        for k, job in jobs.items():
            try:
                results[k] = job.result()
            except (Problem, OSError, ValueError):
                problems.append(f"補助処理 {k} が失敗。該当する範囲は差分で確認してください。")
    parts = results.get("parts", {})
    candidate_data = parts.get("dry")
    if candidate_data is None:
        skipped = any(f[0].endswith(TS) for f in files)
        candidate_data = dict(status="unavailable" if skipped else "not-applicable", issues=[],
                              warnings=["重複の検査が未完了です。"] if skipped else [])
    notes = list(dict.fromkeys(x for g in parts.get("groups", []) for x in g.get("note", [])))
    tf = results.get("Terraform", {})
    fire = results.get("Firestore", {})
    guards = results.get("guards", {})
    # Callers of one function compared with each other. Kept apart from the
    # guard questions: it has no earlier agreement to measure against.
    returns = guards.get("returns", {})
    slicing.attach(returns)
    focus = list(parts.get("observations", []))
    translations = results.get("translations", {})
    for extra in (returns, translations):
        focus.extend(dict(q, focus=True) for q in extra.get("questions", []))
        problems.extend(extra.get("warnings", []))
    problems.extend(parts.get("warnings", []))
    try:
        focus.extend(store_docs.questions(repo, fire.get("stores", [])))
    except (OSError, ValueError):
        problems.append("保存の説明を読み取れません。設計書を確認してください。")
    return dict(
        units=parts.get("units", []),
        related=parts.get("related", []),
        notes=notes + tf.get("notes", []) + fire.get("notes", []),
        claims=results.get("claims", []),
        questions=results.get("questions", [])
        + tf.get("questions", [])
        + fire.get("questions", [])
        + guards.get("questions", [])
        + focus,
        warnings=problems + tf.get("warnings", []),
        dry=candidate_data,
        **({"terraform": tf["metrics"]} if tf else {}),
        **({"ts_guards": guards["metrics"]} if guards else {}),
        **({"slices": returns["slices"]} if returns.get("slices") else {}),
        **({"return_use": returns["metrics"]} if returns.get("metrics") else {}),
    )


def packets(root, meta, *, tracked=None, project_root=None, impact=False, graph=False, delivery='ordered', evidence_steps=False):
    patch = (root / "diff.patch").read_text(encoding="utf8")
    files = numbered(patch, meta["changed"])
    atomic(root / "diff.txt", "\n".join(t[3] for t in files) + "\n")
    with ThreadPoolExecutor(1) as pool:
        other = pool.submit(structure.analyze, root, meta, project_root, tracked)
        result = machine(root, files, meta.get("project", ""))
        structural = other.result()
    duplicates = dry.save(root, result.pop("dry", {}))
    result["questions"].extend(builds.questions(builds.analyze(root, meta, tracked=tracked)))
    result["questions"].extend(ci.questions(ci.analyze(root, meta)))
    result["questions"].extend(structure.questions(structural))
    result["questions"].extend(dry.questions(duplicates))
    guide = projects.guide(meta.get("project", ""), root / "repo", meta["changed"])
    if guide:
        result["guide"] = guide
    pieces = []
    folder = root / "packets"
    folder.mkdir()
    # A small PR can be read in one batch. Packet IDs make interruptions and omissions visible.
    current = []

    def flush():
        if current:
            name = "P" + str(len(pieces) + 1)
            atomic(folder / (name + ".txt"), "\n\n".join(t for f, t in current) + "\n")
            pieces.append(dict(id=name, files=list(dict.fromkeys(f for f, t in current))))
            current.clear()

    for f, _, _, _, d in files:
        for s in chunks(d):
            header = "===== " + f + "\n"
            if sum(len(t) for f, t in current) + len(header) + len(s) > CHUNK:
                flush()
            current.append((f, header + s))
    flush()
    result.update(
        packets=pieces, files=[dict(file=f, added=a, deleted=b) for f, a, b, _, _ in files]
    )
    try:
        result["related"] = related.build(root, result, result["related"])
        # Validate once before publishing. Optional enrichment must not make
        # the original diff inaccessible if an analyzer emits a bad location.
        for _ in related.selected(result, None):
            pass
    except (Problem, KeyError, TypeError, ValueError, OSError):
        result["related"] = []
        result["warnings"].append("関連箇所を準備できません。差分と batch で確認してください。")
    if impact or graph:
        # Existing runs retain their issued prompts and can resume in place.
        result["viewWording"] = 1
        facts = {} if graph else None
        result["impact"] = axes.analyze(root, files, large=large_diff(root, files), facts=facts)
        if warning := result["impact"].get("warning"):
            result["warnings"].append(warning)
    if graph:
        from . import dry_shapes
        from .graph import build
        from .change_ranges import ranges
        changes = ranges(files)
        if not result["impact"].get("warning"):
            dry_shapes.analyze(root, changes, result)
        if evidence_steps:
            from .evidence_steps import VERSION
            result["evidenceVersion"] = VERSION
        result = build(root, result, facts, changes, delivery=delivery, project_root=project_root)
    atomic(root / "plan.json", result)
    return result


def materialize(root, info, plan):
    review = root / "review"
    writer = review / "chat"
    writer.mkdir(parents=True)
    atomic(writer / "want.json", [f"問い{i + 1}" for i in range(len(plan["questions"]))])
    info = dict(
        info,
        created=stamp(),
        warnings=plan["warnings"],
        nfiles=len(plan["files"]),
        npackets=len(plan["packets"]),
        nchecks=len(plan["questions"]),
    )
    inputs = root / "input"
    if (inputs / "tree-id.json").is_file():
        info.update(
            tool_version=__version__,
            verification=1,
            artifacts={name: digest((inputs / name).read_bytes()) for name in (
                "tree-id.json", "inventory.json", "builds.json", "ci.json", "plan.json",
                "architecture.json", "dry.json",
            )},
        )
    if "graph" in plan:
        from .graph import DB, file_digest
        info["graph_sha256"] = file_digest(inputs / DB)
    atomic(root / "source.json", info)


def all_runs():
    if not RUNS.is_dir():
        return []
    result = []
    for d in RUNS.iterdir():
        if (
            d.is_dir()
            and not d.is_symlink()
            and not d.name.startswith(".")
            and (d / "source.json").is_file()
        ):
            result.append((d, load(d / "source.json")))
    return sorted(result, key=lambda pair: pair[1]["created"], reverse=True)


def start(args):
    RUNS.mkdir(mode=0o700, parents=True, exist_ok=True)
    steps = getattr(args, "evidence_steps", False)
    require(not steps or (getattr(args,"graph",False) and not getattr(args,"focus",False)),
            "--evidence-steps は --graph の順送り専用です。--focus は併用できません。")
    with resolve_source(args) as (repo, info):
        graph = getattr(args, "graph", False)
        impact = graph or getattr(args, "impact", False)
        delivery = "split" if getattr(args,"focus",False) else "ordered"
        # A prior run without the group ledger cannot satisfy this reading plan.
        options = dict(info, impact=2) if impact else info
        if graph:
            from .graph import SCHEMA
            options.update(graph=SCHEMA, delivery=delivery, libraryBodies=1)
            if steps:
                from .evidence_steps import VERSION
                options.update(evidenceVersion=VERSION)
        identity = digest(json.dumps(options,
                                     ensure_ascii=False, sort_keys=True).encode())

        def previous():
            for path, saved in all_runs():
                if saved.get("identity") == identity:
                    if graph:
                        from .graph import check_file
                        check_file(path, saved)
                    return path
            return None

        if not args.new and (old := previous()):
            return old, True
        name = f"{'pr' + str(args.pr) if args.pr else 'local'}-{info['head'][:9]}-{uuid.uuid4().hex[:6]}"
        dest = RUNS / name
        with tempfile.TemporaryDirectory(prefix="pr-input-") as tmp:
            path = Path(tmp) / name
            inp = path / "input"
            inp.mkdir(parents=True)
            tracked = {}
            meta = snapshot(repo, info, inp, tracked=tracked)
            project_root = project_folder(args.repo) if args.fetch else repo
            plan = packets(inp, meta, tracked=tracked, project_root=project_root,
                           impact=impact, graph=graph, delivery=delivery, evidence_steps=steps)
            materialize(path, {**meta, "identity": identity}, plan)
            with lock(RUNS / ".sessions"):
                if not args.new and (old := previous()):
                    return old, True
                # The sandbox permits atomic files, but not renaming directory trees.
                dest.mkdir()
                shutil.copytree(path / "input", dest / "input")
                shutil.copytree(path / "review", dest / "review")
                atomic(dest / "source.json", load(path / "source.json"))
    return dest, False


def demo():
    from .demo import create
    return create()


def describe(run):
    info = load(run / "source.json")
    if info.get("demo"):
        return f"{run.name}　練習用です。ほかの記録への書き込みはありません。"
    plan = load(run / "input/plan.json")
    if "extraction" in plan and "graph" in plan:
        from . import extraction
        return extraction.describe(run, info, plan)
    s = [
        f"{run.name}　{info.get('project', '')}　{info['title']}",
        f"対象 {info['base'][:9]} → {info['head'][:9]}",
        f"変更 {info['nfiles']} ファイル、差分 {info['npackets']} 束、関数など {len(plan['units'])} 件、説明中の約束 {len(plan['claims'])} 件、機械からの問い {info['nchecks']} 件。",
    ]
    if "graph" in plan:
        s.append(f"解析グラフの照合は graph {run.name}。")
    if "impact" in plan:
        if jsx := plan["impact"].get("jsx"):
            s.append(jsx_index.overview(jsx) + f" 目次は context {run.name} index。")
        s.append(axes.overview(plan["impact"]) + f" 詳細は context {run.name} impact。")
    if g := plan.get("guide"):
        s.append(f"{g['project']}　対象版の資料は context {run.name} guide で確認できます。")
        if g["missing"]:
            s.append("対象版にない資料　" + "、".join(g["missing"]))
        fires = [q for q in plan["questions"] if q.get("kind") == "Firestore"]
        if fires:
            s.append(
                f"Firestore　問い {len(fires)}件（延べ{sum(len(q['sites']) for q in fires)}か所）。"
            )
    extra = [q["kind"] for q in plan["questions"] if q.get("focus")]
    if extra:
        labels = "、".join(f"{k} {extra.count(k)}件" for k in dict.fromkeys(extra))
        s.append("追加の確認点　" + labels + "。")
    if guard := plan.get("ts_guards"):
        s.append(
            f"TypeScript　比較できた判定 {guard['consensus']}か所、"
            f"異なる扱い {guard['sites']}か所（{guard['questions']}問）。"
        )
    if uses := plan.get("return_use"):
        s.append(
            f"戻り値　解析対象の関数 {uses['functions']}件、"
            f"分岐・結果の差 {uses['questions']}問（値の組 {uses['pairs']}）。"
        )
    if plan.get("slices"):
        s.append(slicing.overview(plan, run.name))
    if tf := plan.get("terraform"):
        coverage = ""
        if "candidates" in tf:
            coverage = f"対象の判定{tf['candidates']}か所のうち比較先あり{tf['comparable']}か所。"
        s.append(
            f"Terraform　{coverage}判定の問い {tf['conditions']}件（{tf['sites']}か所）、"
            f"入力元の違い {tf['origins']}件、関連するリソースの違い {tf['companions']}件。"
        )
    if info["excluded"] and not info.get("verification"):
        s.append(f"差分に含めていない変更が {info['excluded']} 件あります。")
    root = run / "input"
    if info.get("verification"):
        s.append(inventory_overview(root) + f" 詳細は context {run.name} inventory。")
        s.append(builds.overview(root).replace("context ID builds", f"context {run.name} builds"))
        if summary := ci.overview(root, run.name):
            s.append(summary)
        if (root / "architecture.json").is_file():
            s.append(structure.summary(load(root / "architecture.json")))
            s.append(dry.summary(load(root / "dry.json")))
        else:
            s.append("旧形式のため構造・重複の新しい検査は未実施です。")
    else:
        s.append("旧形式の記録。収集範囲と実行検証は未記録です。新規解析は start --new で行います。")
    return "\n".join(s + info["warnings"])


def page(text, number, limit=14000):
    require(number > 0, "ページは1以上で指定してください。")
    first = (number - 1) * limit
    require(first < max(len(text), 1), "指定のページはありません。")
    return text[first : first + limit] + (
        f"\n【続きあり。次は --page {number + 1}】" if first + limit < len(text) else ""
    )


def context(run, topic, page_no):
    return page(context_text(run, topic), page_no)


def question_text(i, q):
    trail = "".join("\n" + step for step in q.get("trail", []))
    return f"問い{i}　{q['title']}\n{q['fact']}{trail}\n{q['ask']}"


def unit_line(x):
    return f"{x['file']}:{x['from']}-{x['to']} {x['kind']} {x['name']}"


def context_text(run, topic, plan=None):
    root = run / "input"
    if plan is None:
        plan = load(root / "plan.json")
    if "extraction" in plan:
        from . import extraction, graph, nine
        if topic == "views":
            return nine.details(run,plan)
        if topic in ("extract", "overview", "graph", "questions") or re.fullmatch("E[1-9][0-9]*",topic):
            graph.check_plan(run, plan)
        if topic == "extract" or re.fullmatch("E[1-9][0-9]*",topic):
            if nine.enabled(plan):
                cards = plan["extraction"]["cards"]
                if topic == "extract":
                    return "\n\n".join(extraction.text(plan["extraction"],c['id']) + nine.prompt(plan,c['id'])
                                        for c in cards) or "抽出対象なし"
                return extraction.text(plan["extraction"], topic) + nine.prompt(plan,topic)
            return extraction.text(plan["extraction"], topic)
        if topic == "libs" or re.fullmatch("Lib[1-9][0-9]*", topic):
            from . import library_evidence
            return library_evidence.details(graph.expand(run), topic)
        if topic == "whole" or re.fullmatch("Q[1-9][0-9]*", topic):
            from . import whole
            full = graph.expand(run)
            return whole.details(full, topic)
        if topic == "ledger":
            return extraction.ledger_text(graph.expand(run))
        if topic in ("units", "index", "references", "impact", "contracts", "slices") or re.fullmatch("[GIRSV][0-9]+",topic):
            if "impact" not in plan:
                plan = graph.expand(run)
            if topic in ("index","impact"):
                return extraction.legacy_index(run, plan, topic)
    if topic == "overview":
        s = [
            describe(run),
            "PRの説明（ここからは資料）",
            (root / "desc.md").read_text(),
        ]
        if "extraction" not in plan:
            s.append("差分の束")
            s.extend(f"{x['id']}  " + ", ".join(x["files"]) for x in plan["packets"])
    elif topic == "guide":
        s = [projects.guide_text(plan.get("guide"), root / "repo")]
    elif topic == "inventory":
        s = [inventory_report(root)]
    elif topic == "builds":
        s = [builds.report(root)]
    elif topic == "ci":
        s = [ci.report(root)]
    elif topic == "architecture":
        s = [structure.report(root)]
    elif topic == "dry":
        s = [dry.report(root)]
        if "dryShapes" in plan.get("extraction", {}).get("coverage", {}):
            from . import dry_shapes
            full = plan if "impact" in plan else graph.expand(run)
            s.extend(dry_shapes.details(full["impact"]))
    elif topic == "slices" or re.fullmatch(r"S[1-9][0-9]*", topic):
        s = slicing.report(plan, topic)
    elif topic in ("index", "references") or re.fullmatch("[IRV][0-9]+", topic):
        s = jsx_index.context(run, plan.get("impact", {}).get("jsx"), topic)
    elif topic == "contracts":
        from . import contract_report
        s = list(contract_report.details(plan.get("graph", {}).get("contracts")))
    elif topic == "graph":
        from .graph import describe as graph_summary
        s = graph_summary(plan.get("graph"))
    elif topic == "impact" or re.fullmatch("G[0-9]+", topic):
        s = axes.context(run, plan.get("impact"), topic)
    elif topic == "questions":
        from . import nine
        s = [question_text(i,q)+nine.prompt(plan, f"問い{i}") for i,q in enumerate(plan["questions"],1)]
    elif topic == "claims":
        s = [f"{x['n']}. {x['src']}　{x['text']}" for x in plan["claims"]]
    elif topic == "units":
        s = [unit_line(x) for x in plan["units"]]
        s += plan["notes"]
    elif topic in {x["id"] for x in plan["packets"]}:
        s = [
            "追加と文脈の番号は変更後、削除は変更前。",
            (root / "packets" / (topic + ".txt")).read_text(),
        ]
    else:
        raise Problem("overview, inventory, builds, ci, architecture, dry, slices, S1, graph, contracts, extract, E1, views, ledger, impact, G01, index, I01, R001, references, V001, guide, questions, claims, units または P1 等を指定してください。")
    return "\n".join(s) or "該当なし"


def read_range(run, reference):
    m = re.fullmatch(r"(?:(repo|before)/)?(.+):(\d+)(?:-(\d+))?", reference)
    require(m, "repo/パス:開始行-終了行 または before/パス:行 を指定してください。")
    side = m[1] or "repo"
    name = m[2]
    require(allowed(name), "このパスは参照できません。")
    base = (run / "input" / side).resolve()
    if name == "desc.md" and not m[1]:
        path = run / "input" / name
    else:
        path = base / name
        require(path.resolve().is_relative_to(base), "対象の範囲を越えています。")
    require(path.is_file(), "その版にファイルがありません。")
    ls = path.read_text().splitlines()
    a = int(m[3])
    b = int(m[4] or a)
    require(1 <= a <= b <= len(ls) and b - a < 220, "行番号が無効か、範囲が220行を超えています。")
    return "\n".join(f"{i:5} {ls[i - 1]}" for i in range(a, b + 1))
