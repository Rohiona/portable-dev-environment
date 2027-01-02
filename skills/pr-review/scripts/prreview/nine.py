"""Explicit, evidence-linked decisions for each extracted card and machine question."""

from collections import Counter
import re
import unicodedata

from .core import Problem, require

V6_LABELS = {
    "A": "現在の不具合", "B": "潜在的な不具合", "C": "セキュリティ", "D": "性能",
    "E": "SOLID", "F": "DRY", "G": "関心の分離", "H": "インターフェース境界", "I": "テストの保証範囲",
}
# Graph labels and issued review text are independently versioned. Renaming
# a label must not change a saved graph or invalidate a pending prompt.
STORED_LABELS = {**V6_LABELS, "J": "アクセシビリティ"}
BY_SCHEMA = {6: V6_LABELS, 7: STORED_LABELS, 8: STORED_LABELS}
LABELS = {**STORED_LABELS, "A": "改修後に不具合が発生している可能性"}
OUTCOMES = ("論点", "未確認", "懸念なし", "対象外")
LOCATION = re.compile(r"((?:repo|before)/[^:\r\n]+|desc\.md):([1-9][0-9]{0,8})(?:-([1-9][0-9]{0,8}))?")


def enabled(plan):
    return plan.get("graph", {}).get("schema") in BY_SCHEMA and "extraction" in plan


def labels(plan):
    """Use the sealed graph version, never the submitted cells or their count."""
    schema = plan["graph"]["schema"]
    if schema >= 8 and plan.get("viewWording") == 1:
        return LABELS
    return BY_SCHEMA[schema]


def display_label(label):
    """Update the human-facing wording without rewriting archived JSON."""
    return LABELS["A"] if label == STORED_LABELS["A"] else label


def axis_range(plan):
    return "A〜" + next(reversed(labels(plan)))


def items(plan):
    return [c["id"] for c in plan["extraction"]["cards"]] + [
        f"問い{i}" for i in range(1, len(plan["questions"])+1)]


def ids(plan):
    return [key + "/" + axis for key in items(plan) for axis in labels(plan)]


def prepare(plan):
    """Build stable local evidence numbers after all graph queries have run."""
    ex = plan["extraction"]
    registry = {}
    for c in ex["cards"]:
        registry[c["id"]] = list(c["refs"])
    for i,q in enumerate(plan["questions"], 1):
        refs = [s.get("ref") for s in q.get("sites", []) if isinstance(s,dict)]
        refs += [q.get("declaration"), *q.get("peers",[])]
        anchors = [ref for ref in refs if isinstance(ref,str) and LOCATION.fullmatch(ref)]
        if not anchors:
            # Some older detectors emit a filename and line only inside fact.
            for c in ex["cards"]:
                if i not in c["questions"]:
                    continue
                pattern = r"(?<![\w./-])(?:(repo|before)/)?" + re.escape(c["file"]) + r":([1-9][0-9]{0,8})(?!\d)"
                for m in re.finditer(pattern, q["fact"]):
                    anchors.append(f"{m[1] or 'repo'}/{c['file']}:{m[2]}")
            if not anchors:
                anchors = [r for c in ex["cards"] if i in c["questions"] for r in c["refs"]]
        registry[f"問い{i}"] = list(dict.fromkeys(anchors))
    ex["viewRefs"] = registry
    ex["coverage"]["viewCount"] = len(registry)*len(labels(plan))


def prompt(plan, key):
    if not enabled(plan):
        return ""
    axes = labels(plan)
    anchors = plan["extraction"]["viewRefs"][key]
    card = key.startswith("E")
    def shorten(r):
        if card:
            return ("+" if r.startswith("repo/") else "-") + r.rsplit(":",1)[1]
        return r
    evidence = "、".join(f"[{i}] {shorten(r)}" for i,r in enumerate(anchors,1))
    return (f"\n{key} の根拠番号　" + (evidence or "[1] 項目の記述のみ。行の根拠は未収録。")
            + f"\n{len(axes)}観点　" + "　".join(f"{k} {v}" for k,v in axes.items())
            + f"\nviews.{key} の {axis_range(plan)} を各1件。各欄に result・固有の理由 note・根拠 refs。論点は topics も指定。")


def _normalized(note):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC",note)).casefold()


def _reason(item, axis, note, empty, prior, *, wording=LABELS):
    require(isinstance(note,str) and 0 < len(note) <= 300 and
            all(ch.isprintable() or ch == "　" for ch in note),
            f"{item}/{axis} の理由を300字以内の1行で指定してください。")
    # Ignore a leading item label, but do not strip the first letter of a
    # normal word such as "API" when comparing two reasons.
    original = _normalized(note)
    prefix = rf"^\s*{axis}(?:[\W_]+|$)"
    trimmed = re.sub(prefix, "", unicodedata.normalize("NFKC", note), flags=re.I)
    value = _normalized(trimmed).removeprefix(_normalized(STORED_LABELS[axis]))
    if wording[axis] != STORED_LABELS[axis]:
        value = value.removeprefix(_normalized(wording[axis]))
    generic = {_normalized(x) for x in empty | set(OUTCOMES) |
               {"なし","該当なし","該当しない","関連なし","関係なし","影響なし","問題ありません",
                "問題はありません","確認済み","要確認","対象外です","大丈夫","OK","N/A","不要"}}
    require(value and value not in generic, f"{item}/{axis} は判定だけでなく理由か不足資料を示してください。")
    require(not {original, value}.intersection(prior),
            f"{item}/{axis} の理由が他の観点と同じです。観点ごとに根拠を書いてください。")
    prior.update((original, value))


def _evidence(name, raw, anchors, card, check_line):
    require(isinstance(raw,list) and raw, f"{name} に根拠 refs が必要です。")
    values, matched = [], False
    for r in raw:
        if type(r) is int:
            require(1 <= r <= max(1,len(anchors)), f"{name} の根拠番号が範囲外です。")
            value = anchors[r-1] if anchors else "項目の記述（根拠行なし）"
            matched = True
        else:
            m = LOCATION.fullmatch(r) if isinstance(r,str) else None
            require(m and int(m[2]) <= int(m[3] or m[2]), f"{name} の参照形式が不正です。")
            value = r
            if check_line:
                check_line(r)
            if r in anchors or (card and any(
                    m[1] == f"{s['side']}/{card['file']}" and s["start"] <= int(m[2]) <= s["end"]
                    for s in card["ranges"])):
                matched = True
        require(value not in values, f"{name} の根拠が重複しています。")
        values.append(value)
    require(matched, f"{name} はこの項目に結び付く根拠を最低1件含めてください。")
    return values


def _validate(plan, item, cells, summary, empty, check_line=None):
    axes = labels(plan)
    if not isinstance(cells,dict) or cells.keys() != axes.keys():
        missing = [axis for axis in axes if not isinstance(cells,dict) or axis not in cells]
        message = f"{item} の{len(axes)}観点は {axis_range(plan)} が各1件必要です。"
        raise Problem(message + ("未提出 " + "・".join(missing) if missing else "余分な観点があります。"))
    anchors = plan["extraction"]["viewRefs"][item]
    card = next((c for c in plan["extraction"]["cards"] if c["id"] == item), None)
    union, reasons, evidence = set(), set(), {}
    for letter in axes:
        cell = cells[letter]
        name = item + "/" + letter
        require(isinstance(cell,dict) and set(cell) <= {"result","note","refs","topics"} and
                cell.get("result") in OUTCOMES, f"{name} の判定形式が不正です。")
        _reason(item, letter, cell.get("note"), empty, reasons, wording=axes)
        evidence[letter] = _evidence(name, cell.get("refs"), anchors, card, check_line)
        topics = cell.get("topics",[])
        require(isinstance(topics,list) and all(isinstance(t,str) and t for t in topics)
                and len(topics) == len(set(topics)) and bool(topics) == (cell["result"]=="論点"),
                f"{name} は論点のときだけ topics で対応する候補を指定してください。")
        require(anchors or cell["result"] in ("対象外","未確認") or len(evidence[letter]) > 1,
                f"{name} は根拠行が不足しています。未確認にするか実在の行を追加してください。")
        union.update(topics)
    topics = summary.get("topics" if card else "findings", [])
    require(isinstance(topics,list) and all(isinstance(t,str) for t in topics)
            and set(topics) == union, f"{item} の{len(axes)}観点の論点と候補・相談の対応が一致しません。")
    unknown = any(c["result"] == "未確認" for c in cells.values())
    if card:
        expected = "論点" if union else "未確認" if unknown else "対象外"
        valid = summary.get("result") == expected
    else:
        # A conditional finding can accompany a question left unresolved.
        valid = (summary.get("result") in ("反例あり","未確認") if union
                 else summary.get("result") == ("未確認" if unknown else "反例なし"))
    require(valid, f"{item} の全体判定と{len(axes)}観点の論点・未確認が一致しません。")
    return evidence


def _parents(row):
    return {**row.get("reviews",{}), **row.get("viewChecks",{})}


def submission(plan, work, payload, empty, check_line):
    """Validate before calling the finding collector. Never supply missing decisions."""
    reviews = payload.get("reviews",{})
    checks = payload.get("checks",[])
    require(isinstance(reviews,dict) and all(isinstance(c,dict) and isinstance(c.get("id"),str)
            for c in checks), "判定の対象を reviews・checks で指定してください。")
    q = {c["id"]:dict(result=c.get("result"), findings=c.get("findings",[])) for c in checks}
    summary = {**reviews, **q}
    views = payload.get("views",{})
    require(isinstance(views,dict) and views.keys() == summary.keys() and len(q)==len(checks)
            and set(q) <= {f"問い{i+1}" for i in range(len(plan["questions"]))}
            and (summary or "views" not in payload),
            f"{len(labels(plan))}観点の views は今回の各カードと各問いに1組ずつ必要です。概要には含めません。")
    earlier = {k:v for prev in work for k,v in prev.get("views",{}).items()}
    previous = {k:v for prev in work for k,v in _parents(prev).items()}
    for item, cells in views.items():
        require(item in plan["extraction"]["viewRefs"] and isinstance(summary[item],dict),
                "views の対象番号が無効です。")
        _validate(plan,item,cells,summary[item],empty,check_line)
        if item in earlier:
            require(earlier[item]==cells and previous[item]==summary[item],f"{item} の判定は受理済みです。")
    new = {k:v for k,v in views.items() if k not in earlier}
    result = dict(views=new) if new else {}
    if q.keys() & new.keys():
        result["viewChecks"] = {k:v for k,v in q.items() if k in new}
    return result


def _collect(plan, work, empty, checks=None):
    recorded = {}
    for row in work:
        views, parents = row.get("views",{}), _parents(row)
        require(isinstance(views,dict) and views.keys()==parents.keys()
                and not (views.keys() & recorded.keys()), "受理した観点別の判定に欠落または重複があります。")
        if "step" in row:
            key = row["step"]["id"]
            require(set(views) == (set() if key=="概要" or key.startswith("K") else {key}), "受付順と views の対象が一致しません。")
        for item, cells in views.items():
            require(item in plan["extraction"]["viewRefs"], "views の対象が不明です。")
            refs = _validate(plan,item,cells,parents[item],empty)
            if checks is not None and item.startswith("問い"):
                q = checks.get(item)
                require(q and parents[item] == dict(result=q["result"], findings=q.get("findings",[])),
                        f"{item} の回答と観点別の記録が一致しません。")
            recorded[item] = cells, refs
    return recorded


def _progress(plan, recorded):
    missing = [key for key in items(plan) if key not in recorded]
    counts = Counter(v["result"] for cells,_ in recorded.values() for v in cells.values())
    count = len(labels(plan))
    return dict(axisCount=count, expected=len(items(plan))*count, recorded=sum(counts.values()),
                outcomes=dict(counts), missing=missing)


def progress(plan, work, empty, checks=None):
    return _progress(plan,_collect(plan,work,empty,checks))


def report(plan, work, keys, empty):
    recorded = _collect(plan,work,empty)
    rows = []
    for item in items(plan):
        if item not in recorded:
            continue
        cells, refs = recorded[item]
        for axis,label in labels(plan).items():
            c = cells[axis]
            targets = [keys.get(t,t) for t in c.get("topics",[])]
            rows.append(dict(id=f"{item}/{axis}", item=item, axis=axis, label=label,
                             result=c["result"], note=c["note"], refs=refs[axis], targets=targets))
    return dict(viewProgress=_progress(plan,recorded), views=rows)


def validate_plan(plan):
    ex = plan["extraction"]
    require(set(ex.get("viewRefs",{})) == set(items(plan)) and
            ex["coverage"].get("viewCount") == len(ids(plan)),
            f"{len(labels(plan))}観点の対象と提出予定の項目が一致しません。")


def guide(plan):
    from .core import ROOT
    # Ordered runs verify a digest of the entire issued page, including this example.
    if plan["graph"]["schema"] == 6:
        name = "nine-views-v6.md"
    else:
        name = "nine-views.md" if labels(plan) == LABELS else "nine-views-v7.md"
    return (ROOT.parent / "references" / name).read_text(encoding="utf8").strip()


def details(run, plan):
    from . import intake, graph, results
    from .core import lines
    require(enabled(plan), "この回は観点別の記録に対応していません。")
    graph.check_plan(run, plan)
    if (run/"done.json").exists():
        intake.verify_receipt(run)
    state = intake.current(run)
    keys = {k:v["id"] for k,v in intake.registered(lines(run/"review/chat/out.jsonl")).items()}
    data = report(plan, lines(run/"work.jsonl"), keys, intake.EMPTY_REASON)
    progress = state["viewProgress"]
    out = [f"{progress['axisCount']}観点の記録 {progress['recorded']}/{progress['expected']}欄。確認内容の正しさは別途判断します。"]
    for r in data["views"]:
        out.append(f"{r['result']}　" + results.view_text(r))
    if progress["missing"]:
        out.append("未提出 " + "、".join(progress["missing"]))
    return "\n".join(out)
