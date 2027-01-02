"""Build question-specific evidence from a frozen graph, without choosing an outcome."""
import json

from . import contract_report, nine, shared_members, slicing
from .core import require

_KINDS = {"境界の制約": "contract", "共通設定の影響範囲": "contract", "テストの保証範囲": "test"}


def _anchors(full, number, q):
    for site in q.get("sites", []):
        if isinstance(site, dict) and site.get("ref"):
            yield "対象", site["ref"]
    if q.get("declaration"):
        yield "宣言", q["declaration"]
    for ref in q.get("peers", []):
        yield "比較先", ref
    for ref in full.get("extraction", {}).get("viewRefs", {}).get(f"問い{number}", []):
        yield "関連箇所", ref


def _trace_parts(full, trace, quote):
    ref = trace["ref"]
    file = ref.rsplit(":", 1)[0]
    parts = []
    if trace.get("scope"):
        parts.append("利用先の範囲　" + trace["scope"])
    for n in trace.get("tests", []):
        quote(parts, "判定", f"{file}:{n}")
    for entry in trace.get("enters", []):
        for lines in entry["lines"]:
            quote(parts, f"{entry['value']} の分岐", f"{file}:{lines}")
    sid = trace.get("sliceId")
    rows = [s for s in full.get("slices", []) if sid and s["id"] == sid and s["ref"] == ref]
    if len(rows) != 1:
        parts.append(f"{ref} の経路が未特定です。判定後の処理を確認してください。")
        return parts

    row = rows[0]
    quote(parts, "宣言", row["declaration"])
    for source in row["inputs"]:
        quote(parts, "入力元 " + source["kind"], source["ref"])
    parts.extend("未解決　" + gap for gap in row["gaps"])
    parts.extend(slicing.routes(row))
    for route in row["routes"]:
        for via in route["via"]:
            quote(parts, "経由", via)
        for end in route["ends"]:
            quote(parts, end["kind"], end["ref"])
    old = row.get("before") or {}
    if old.get("scope"):
        previous = old["scope"].rsplit(":", 1)[0]
        parts.append("変更前の同名処理　" + old["scope"] + "（動作の一致は未確認）")
        for n in old["checks"] + old["exits"] + [c["line"] for c in old["calls"]]:
            quote(parts, "変更前", f"{previous}:{n}")
    parts.extend("変更前の未解決　" + gap for gap in old.get("gaps", []))
    return parts


def _contract_refs(full, q, parts, quote):
    report = full.get("graph", {}).get("contracts", {})
    current = report.get("repo", {})
    if q.get("kind") == "共通設定の影響範囲":
        # The question itself samples at most two callers. Only follow the
        # pair whose generated question, including the sampled sites, matches.
        rows = {r["id"]:r for r in current.get("sharedMembers", [])}
        for pair in report.get("sharedChanges", []):
            one = dict(repo=current, sharedChanges=[pair])
            if q not in shared_members.questions(one, contract_report._item):
                continue
            row = rows[pair["after"]]
            if row["guard"]:
                quote(parts, "表示条件", shared_members.ref(row["guard"]))
            for site in pair["sites"]:
                quote(parts, "変更行外の呼び出し", shared_members.ref(site))

    if q.get("kind") == "境界の制約":
        for pair in current.get("guards", []):
            refs = ["repo/" + pair[key] for key in ("from", "to")]
            if (q["title"] != f"{pair['pair']} の {pair['field']} の制約"
                    or refs != [s["ref"] for s in q["sites"]]):
                continue
            for stage in pair["stages"]:
                label = ("送信", "受信", "後続処理")[stage["stage"]]
                for guard in stage["guards"]:
                    quote(parts, label + "の条件", "repo/" + guard["at"])
                    quote(parts, label + "の定義", "repo/" + guard["definition"])
                parts.extend(label + "　" + text for text in stage["notes"])
            cases = []
            for sample in pair["samples"]:
                outcomes = [{True:"通過", False:"拒否", None:"未確認"}[v] for v in sample["allowed"]]
                cases.append(json.dumps(sample["input"], ensure_ascii=False) + "　" + " → ".join(outcomes))
            parts.append("入力を送信・受信・後続処理に個別に当てた静的な結果\n" + "\n".join(cases))


def groups(full, number, excerpt):
    """Only structured references and previously bound anchors may request source."""
    require(type(number) is int and 1 <= number <= len(full["questions"]), "指定された問いがありません。")
    q = full["questions"][number - 1]
    title = f"問い{number}　{q['title']}"
    seen = set()

    def quote(parts, label, ref):
        if ref in seen:
            return
        seen.add(ref)
        code = excerpt(ref) if nine.LOCATION.fullmatch(ref) else ""
        parts.append(f"{label}　{ref}\n" + (code or "原文は未収録です。"))

    # The original wording and explicit qualifications remain available even
    # when the engine could not attach a single source line to this question.
    main = ["\n".join([q["fact"], *q.get("trail", []), q["ask"]])]
    result = [(_KINDS.get(q.get("kind"), "question"), title, main)]
    if q.get("kind") == "条件と更新先":
        records = full.get("graph", {}).get("whole", {}).get("records", [])
        matches = [r for r in records if r["question"] == q]
        require(len(matches) == 1, "問いと更新経路を一意に対応付けられません。")
        record, = matches
        trace = []
        if not record["oldCallerObserved"]:
            trace.append("旧画面を表示する呼び出し元は未特定です。")
        for t in record["trace"]:
            # Distinct expressions can share the same line.
            seen.add(t["ref"])
            scope = "変更範囲" if t["changed"] else "変更外"
            trace.append(f"{t['ref']}　{t['kind']}（{scope}）\n{t['code']}")
        if trace:
            result.append(("whole", title + "　操作から更新先まで", trace))

    for label, ref in _anchors(full, number, q):
        quote(main, label, ref)
    _contract_refs(full, q, main, quote)
    for item in q.get("trace", []):
        parts = _trace_parts(full, item, quote)
        result.append(("trace", title + "　戻り値の利用先 " + item["ref"], parts))
    return result
