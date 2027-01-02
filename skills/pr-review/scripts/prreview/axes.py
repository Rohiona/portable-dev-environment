"""Record each group's independent review decisions with the normal submission receipt."""

from collections import Counter
from pathlib import Path
import re
import tempfile

from . import jsx_index, nine
from .core import ENGINE, ROOT, Problem, atomic, lines, load, node_env, require, run_child

AXES = dict(zip("ABCDEFGH", (nine.LABELS["A"], "潜在的な不具合", "セキュリティ方針", "性能",
                            "SOLID", "DRY", "関心の分離", "インターフェース境界")))
RESULTS = ("論点", "未確認", "対象外")
SOURCE = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
LOCATION = re.compile(r"([+-]) *([1-9][0-9]*) ")
ADVICE = re.compile(r"相談[1-9][0-9]*")


def spec(root, files):
    """Use the same old/new line numbers as the review packets, including deletions."""
    changes = []
    for name, added, deleted, _, display in files:
        if not name.endswith(SOURCE):
            continue
        row = dict(path=name, repo=[], before=[])
        for line in display.split("\n"):
            if m := LOCATION.match(line):
                row["repo" if m[1] == "+" else "before"].append(int(m[2]))
        require((len(row["repo"]), len(row["before"])) == (added, deleted),
                "影響範囲の変更行数が差分と一致しません。")
        if added or deleted:
            changes.append(row)
    return {"root": str(root.resolve()), "files": changes}


def _manual(request, reason):
    """An unavailable analyzer must neither discard the diff nor imply zero work."""
    from .impact import Sources
    src = Sources(Path(request["root"]), request["files"])
    groups = []
    for i, item in enumerate(request["files"], 1):
        name = item["path"]
        refs = [src.ref(side, dict(file=name, line=n))
                for side in ("repo", "before") for n in item[side]]
        groups.append(dict(id=f"G{i:02d}", text=f"要手動確認 {name}　{reason}", refs=refs,
                           members=[], edges=[], tag="unknown"))
    return dict(groups=groups, counts=dict(rows=None, groups=len(groups)),
                gaps=[dict(group=None, ref=None, reason=reason)], warning=reason)


def analyze(root, files, *, large=False, facts=None):
    from .impact import assemble
    request = spec(root, files)
    if not request["files"]:
        return {"groups": [], "counts": {"rows": 0, "groups": 0}, "gaps": []}
    if facts is not None:
        request["decisions"] = True
    request["jsx"] = any(f["repo"] and f["path"].endswith((".tsx", ".jsx", ".js", ".mjs", ".cjs"))
                         for f in request["files"])
    if large:
        return _manual(request, "差分が解析上限を超えたため、変更行をファイル単位で確認してください。")
    with tempfile.TemporaryDirectory(prefix="review-impact-") as tmp:
        source = Path(tmp) / "source.json"
        out = Path(tmp) / "scan"
        out.mkdir()
        atomic(source, request)
        try:
            run_child(["node", ENGINE / "impact/scan.cjs", source, out], env=node_env(), seconds=120)
        except Problem as exc:
            return _manual(request, f"影響範囲の解析未完了。{exc} 変更行をファイル単位で確認してください。")
        if facts is not None:
            facts.update({side: load(out / (side + "-decisions.json")) for side in ("before", "repo")})
        result = assemble(root, out)
        if request["jsx"]:
            from .jsx_groups import build
            scan = load(out / "jsx.json")
            if scan["totals"]:
                result["jsx"] = build(root, scan)
    groups = result["groups"]
    require(len({g["id"] for g in groups}) == len(groups) and
            all(re.fullmatch(r"G[0-9]+", g["id"]) and g["text"] and g["refs"] for g in groups),
            "影響範囲の組番号、説明または根拠が不完全です。")
    return result


def overview(impact):
    groups = impact["groups"]
    gaps = impact.get("gaps", [])
    count = impact["counts"]["rows"]
    state = "解析未完了・手動確認" if count is None else f"変更前後の受け渡し {count}件、影響範囲"
    return (f"{state} {len(groups)}組、"
            f"8観点の評価 {len(groups) * len(AXES)}欄。解析の未解決 {len(gaps)}件。")


def warnings(gaps):
    """Group-local limits are already attached to the evidence. Keep the global ones here."""
    for gap in gaps:
        if gap["group"] is None:
            count = f"　{gap['count']}件" if "count" in gap else ""
            yield f"解析の未解決　{gap['reason']}　{gap.get('ref') or ''}{count}".rstrip()


def context(run, impact, topic):
    require(impact is not None, "影響範囲の資料がありません。新しい回は start --impact で準備します。")
    groups = impact["groups"]
    if topic == "impact":
        out = [overview(impact)]
        if groups:
            out.extend([(ROOT.parent / "references/axes.md").read_text(encoding="utf8").strip(),
                        "各組を pr-review context " + run.name + " G番号 で確認してください。"])
            out.extend(f"{g['id']}　{g['text'].splitlines()[0]}" for g in groups)
        else:
            out.append("組の評価は不要です。通常の差分と機械の問いを確認してください。")
        out.extend(warnings(impact.get("gaps", [])))
        return out
    group = next((g for g in groups if g["id"] == topic), None)
    require(group, "その組はありません。context ID impact で組番号を確認してください。")
    out = [topic, group["text"], "この組の根拠番号"]
    locations = {}
    for i, ref in enumerate(group["refs"], 1):
        path, line = ref.rsplit(":", 1)
        end = group.get("spans", {}).get(ref)
        locations.setdefault(path, []).append(f"［{i}］{line}" + (f"〜{end}" if end else ""))
    for path, refs in locations.items():
        out.extend((path, "　".join(refs)))
    for row in lines(run / "work.jsonl"):
        if cells := row.get("axes", {}).get(topic):
            out.extend(f"{k} {AXES[k]}　{cell['result']}　{cell['note']}　根拠 {cell['refs']}　"
                       + "、".join(cell.get("topics", [])) for k, cell in cells.items())
    return out


def _content(value, empty):
    return (isinstance(value, str) and len(value) <= 500 and
            value.strip().rstrip("。.．").strip().casefold() not in empty and
            all(c.isprintable() or c == "　" for c in value))


LINE = re.compile(r"((?:repo|before)/[^:\r\n]+):([1-9][0-9]{0,8})")


def _locations(g, values, at, check_line=None):
    """One reference must anchor this group. Further evidence can be in other files."""
    require(isinstance(values, list) and values, f"{at} に根拠行が必要です。")
    resolved, anchored = [], False
    for value in values:
        if type(value) is int and 1 <= value <= len(g["refs"]):
            value = g["refs"][value-1]
        match = isinstance(value, str) and LINE.fullmatch(value)
        require(match, f"{at} の根拠番号または原文の指定が無効です。")
        if value in g["refs"]:
            anchored = True
        else:
            if check_line:
                check_line(value)
            for start, end in g.get("spans", {}).items():
                path, line = start.rsplit(":", 1)
                if path == match[1] and int(line) <= int(match[2]) <= end:
                    anchored = True
                    break
        resolved.append(value)
    require(anchored and len(set(resolved)) == len(resolved),
            f"{at} の根拠が組の範囲外か重複しています。")
    return resolved


def _decision(at, cell, keys, empty, *, comparison=False):
    fields = {"result", "note", "topics"}
    if not comparison:
        fields.add("refs")
    require(isinstance(cell, dict) and set(cell) <= fields and cell.get("result") in RESULTS,
            f"{at} の評価形式が違います。")
    require(_content(cell.get("note"), empty), f"{at} に具体的な理由を記入してください。")
    topics = cell.get("topics", [])
    require(isinstance(topics, list) and all(isinstance(x, str) and x in keys for x in topics)
            and len(set(topics)) == len(topics) and bool(topics) == (cell["result"] == "論点"),
            f"{at} は論点の場合だけ登録済みの候補か相談に結び付けてください。")
    return topics


def _check(g, cells, keys, empty, check_line):
    name = g["id"]
    require(isinstance(cells, dict) and cells.keys() == AXES.keys(),
            f"{name} の A〜H は各1件、計8件必要です。")
    linked = set()
    for k, cell in cells.items():
        at = name + k
        linked.update(_decision(at, cell, keys, empty))
        _locations(g, cell.get("refs"), at, check_line)
    return linked


def collect(plan, work, keys, empty, submission=None, check_line=None):
    """Validate decisions and their consultations together, including persisted retries."""
    extracted = "extraction" in plan
    recorded, reviewed, advice = {}, {}, {}
    if extracted:
        extraction = plan["extraction"]
        cards = extraction["cards"]
        decision_ids = {c["id"] for c in cards}
        require("impact" not in plan and len(decision_ids) == len(cards) == extraction["coverage"]["files"]
                and all(isinstance(k, str) and re.fullmatch(r"E[1-9][0-9]*", k) for k in decision_ids),
                "抽出カードの番号が不正か、旧形式の資料が混在しています。")
        fields = {"reviews": reviewed}
        subject = "抽出カード"
    else:
        impact = plan.get("impact", {})
        index = {g["id"]: g for g in impact.get("groups", [])}
        decision_ids = {p["id"] for p in impact.get("jsx", {}).get("comparisons", [])}
        fields = {"axes": recorded, "comparisons": reviewed}
        subject = "組または比較"
    additions = {}
    for row in [*work, *([submission] if submission is not None else [])]:
        if extracted:
            require(row.get("checked", []) == [] and not {"axes", "comparisons"}.intersection(row),
                    "抽出カードの判定は reviews に記入し、checked・axes・comparisons は省いてください。")
        else:
            require("reviews" not in row, "この回には抽出カードがありません。")
        has_decisions = not fields.keys().isdisjoint(row)
        if "consultations" not in row and not has_decisions:
            continue
        comments = row.get("consultations", {})
        require(isinstance(comments, dict) and has_decisions,
                f"設計相談には対応する{subject}が必要です。")
        new = {}
        for key, text in comments.items():
            require(isinstance(key, str) and ADVICE.fullmatch(key) and _content(text, empty),
                    "設計相談には相談番号と500字以内の具体的な文面が必要です。")
            require(key not in advice or (row is submission and advice[key] == text),
                    f"{key} は登録済みです。別の相談には新しい番号を使ってください。")
            if key not in advice:
                new[key] = text
        advice.update(new)
        available = set(keys) | set(advice)
        linked = set()
        for field, store in fields.items():
            if field not in row:
                continue
            data = row[field]
            require(isinstance(data, dict) and data, f"{field} は番号ごとに提出してください。")
            for name, value in data.items():
                if field == "axes":
                    require(name in index, "影響範囲の組番号が無効です。")
                    linked.update(_check(index[name], value, available, empty,
                                         check_line if row is submission else None))
                else:
                    require(name in decision_ids, "抽出カードの番号が無効です。" if extracted
                            else "判定対象の JSX 比較番号が無効です。")
                    linked.update(_decision(name, value, available, empty, comparison=True))
                if name in store:
                    require(row is submission and value == store[name], f"{name} は提出済みです。")
                else:
                    store[name] = value
                    if row is submission:
                        additions.setdefault(field, {})[name] = value
        require(comments.keys() <= linked, f"設計相談を該当する{subject}の論点に結び付けてください。")
        if row is submission and new:
            additions["consultations"] = new
    return recorded, reviewed, advice, additions


def report(plan, work, keys, empty):
    data, reviewed, advice, _ = collect(plan, work, keys, empty)
    sources = {k: [] for k in advice}

    def outcome(name, cell, refs):
        targets = []
        for ref in cell.get("topics", []):
            if ref in advice:
                sources[ref].append(name)
            targets.append(keys.get(ref, ref))
        return dict(id=name, result=cell["result"], reason=cell["note"], refs=refs,
                    targets=list(dict.fromkeys(targets)))

    if "extraction" in plan:
        rows = []
        extraction = plan["extraction"]
        for card in extraction["cards"]:
            name = card["id"]
            require(name in reviewed, f"{name} の判定がありません。")
            rows.append(dict(outcome(name, reviewed[name], card["refs"]), file=card["file"]))
        result = dict(reviews=rows, extraction=dict(coverage=extraction["coverage"],
                      counts=dict(Counter(r["result"] for r in rows))))
    else:
        result = _impact_report(plan, data, reviewed, outcome)
    result["consultations"] = [dict(id=k, text=v, sources=sources[k]) for k, v in advice.items()]
    return result


def _impact_report(plan, data, reviewed, outcome):
    impact = plan["impact"]
    labels = AXES if plan.get("viewWording") == 1 else dict(AXES, A=nine.STORED_LABELS["A"])
    rows = []
    for g in impact["groups"]:
        name = g["id"]
        require(name in data, f"{name} の8観点の記録がありません。")
        for k, label in labels.items():
            cell = data[name][k]
            rows.append(dict(outcome(name+k, cell, _locations(g, cell["refs"], name+k)), axis=label))
    result = dict(assessments=rows, impact=dict(summary=overview(impact),
                  counts=dict(Counter(r["result"] for r in rows)), gaps=impact.get("gaps", [])))
    if index := impact.get("jsx"):
        result.update(jsx_index.report(index, reviewed, outcome))
    return result
