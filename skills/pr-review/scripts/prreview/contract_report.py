"""Summarise only explicit links. No review outcome is inferred from static tests."""

from collections import Counter

from .contract_graph import location
from . import shared_members
from .core import require


def _ref(site, side="repo"):
    return f"{side}/{location(site)}"


def _item(title, fact, ask, refs, kind="境界の制約"):
    refs = list(dict.fromkeys(refs))
    return dict(kind=kind, title=title, fact=fact, ask=ask, focus=True,
                sites=[dict(ref=r) for r in refs], trail=["根拠　" + " → ".join(refs)])


def _name(row):
    return row["name"] or _ref(row["declaration"])


def _label(text):
    return "「" + " ".join(text.split())[:100] + "」"


def _fixed_questions(report):
    for pair in report.get("contrasts", []):
        f = pair["fixture"]
        refs = [_ref(pair["before"], "before"), _ref(f["source"]), _ref(pair["assertion"]),
                _ref(pair["declaration"]), _ref(f["site"])]
        keys = []
        for actual in pair["sources"]:
            lookup = actual["lookup"]
            keys.append(lookup["namespace"] + " / " + lookup["key"])
            refs.append(_ref(actual["site"]))
            refs.extend(_ref(c["site"]) for c in lookup["catalogs"] if c["site"])
        key = "、".join(dict.fromkeys(keys))
        yield _item(f"{pair['name']} のテスト用の値と実際の翻訳",
                    f"テストは {f['parameter']}.{f['field']} と期待値を"
                    f"{_label(pair['previous'])}から{_label(f['value'])}に変更しています。"
                    f"利用側は同じ引数に翻訳キー {key} の結果を渡します。"
                    "この検証式は辞書の文言だけが変わっても検出できません。",
                    "実際に表示される文言はどこで確認しますか。関数が値を選ぶ処理だけを検査する意図なら、その範囲で判断してください。",
                    refs, "テストの保証範囲")


def questions(report):
    for loss in report["losses"]:
        old, new = loss["before"], loss["repo"]
        label = new["field"] or f"第{new['index']+1}引数"
        prior = "・".join(dict.fromkeys(e["field"] for e in old["effects"]))
        yield _item(f"{new['name']} が受け取る {label} の使い道",
                    f"{new['value']} は変更前の {old['name']} で" +
                    (f" {prior} に渡っていました。" if prior else "参照されていました。") +
                    f"変更後も同じ式を渡し、型に {label} がありますが、受け側で読み取りを確認できません。",
                    "この値を使っていた処理は、別の経路で同じ役割を果たしていますか。",
                    [_ref(old["actual"], "before"), *[_ref(x["site"], "before") for x in old["uses"]],
                     _ref(new["actual"]), _ref(new["declared"]), _ref(new["parameter"])])
    current = report["repo"]
    for wire in current["requests"]:
        for field in wire["fields"]:
            uses = [v for v in field["uses"] if v["kind"] == "fetch-target"]
            if not uses:
                continue
            guards = [v for v in field["receiver"] if v["kind"] == "guard"]
            note = ("受信側の条件が取得先をどこまで制限するかは未確認です。" if guards else
                    "この項目を直接判定する条件は受信処理で特定できません。")
            yield _item(f"{wire['name']} の取得先の制約",
                        f"送信した {field['name']} を、受信側で fetch の取得先に使っています。" + note,
                        "許可する取得先の範囲をどこで保証しますか。共通処理の制約も確認してください。",
                        [_ref(field["site"]), _ref(wire["receiver"]), *[_ref(x["site"]) for x in guards+uses]])
        for response in wire["responses"]:
            yield _item(f"{wire['name']} の応答を型の確認なしで参照できる箇所",
                        f"応答を any として {response['path']} を読み出しています。型の検査はこの参照に効きません。",
                        "実際の応答が想定した形か、どこで確かめていますか。項目がない場合と型が違う場合はどう扱いますか。",
                        [_ref(wire["site"]), _ref(response["cast"]), _ref(response["site"])])
    for pair in current["guards"]:
        different = [r for r in pair["samples"] if True in r["allowed"] and False in r["allowed"]]
        if different:
            case = different[0]
            states = " → ".join({True:"通過", False:"拒否", None:"未確認"}[x] for x in case["allowed"])
            value = "null" if case["input"] is None else case["input"]
            yield _item(f"{pair['pair']} の {pair['field']} の制約",
                        f"{value} を各検査に個別に当てると、送信側・受信側・後続処理の順で {states} です。",
                        "変換の有無と、各入口で実際に許す値の範囲を確認してください。",
                        ["repo/" + pair["from"], "repo/" + pair["to"]])
    tests = current["tests"]
    for shape in tests["shapes"]:
        if shape["checks"] or shape["innerChecks"]:
            # A positive assertion is evidence only for its particular scenario.
            # Keep the full partition check in the contract overview.
            continue
        refs = [_ref(t["site"]) for t in shape["conditions"] if t["kind"] in
                ("array", "properties", "length", "recursion")]
        yield _item(f"{shape['name']} の境界条件を確かめるテスト",
                    f"配列とオブジェクトを区別して再帰処理します。収録したテスト{tests['files']}ファイルから、"
                    "この関数か再帰処理の戻り値を直接比較する検証式を特定できません。",
                    "空の配列、入れ子、値がない場合の結果をどのテストで確認していますか。呼び出し元からの検査も含めて確認してください。",
                    [_ref(shape["entry"]), *refs], "テストの保証範囲")


    yield from _fixed_questions(report)
    yield from shared_members.questions(report, _item)


def _test_summary(report):
    if not report.get("origins"):
        return []
    before = report["origins"]["before"]
    current = report["origins"]["repo"]
    if not current and not before:
        return []
    lines = []
    for name, entries in (("変更前", before), ("変更後", current)):
        comments = [a for row in entries for a in row["assertions"]]
        altered = [a for a in comments if a["changed"]]
        linked = sum(a["linked"] for a in altered)
        lines.append(f"{name}　テストから追跡した呼び出し{len(entries)}件。"
                     f"差分にかかる検証式{len(altered)}件、うち戻り値と期待値を照合できた式{linked}件。")
    return lines


def _test_details(report):
    for rev, rows in report.get("origins", {}).items():
        for row in rows:
            label = "テスト側の除外指定" if row["skipped"] else {
                "render":"描画", "call":"呼び出し", "expect":"検証式", "input":"入力の定義を参照"
            }[row["seed"]["kind"]]
            groups = "・".join(row["groups"])
            yield (f"{label}　{_ref(row['call'],rev)} → {_name(row)}　{_ref(row['declaration'],rev)} " + groups).rstrip()
            if row.get("modulePath"):
                yield "  動的な読込　" + " → ".join(_ref(v, rev) for v in row["modulePath"])
            for a in row["assertions"]:
                verdict = (a.get("reason") or ("具体的な入力" if a["direct"] else "入力の一部は未確定"))
                yield f"  {_ref(a['site'],rev)}　{a['matcher']} {a['expected'][:100]}　{verdict}"
                f = a.get("fixture")
                if not f:
                    continue
                yield (f"  テストの固定値 {_label(f['value'])}　{_ref(f['source'],rev)}"
                       f" → {f['parameter']}.{f['field']}　{_ref(f['site'],rev)} で返却")
                for arg in f["production"]:
                    yield f"  利用側の別経路　{_ref(arg['site'],rev)}　{arg['expression']}"
                    if "lookup" not in arg:
                        continue
                    lookup = arg["lookup"]
                    yield f"  翻訳キー {lookup['namespace']} / {lookup['key']}。この検証式では辞書を経由しません。"
                    for entry in lookup["catalogs"]:
                        resource = entry["site"]
                        if resource:
                            yield f"  {entry['language']}　{_ref(resource,rev)}　{_label(resource['value'])}"
                        else:
                            yield f"  {entry['language']}　辞書内の項目は未解決"


def summary(report):
    require(report, "この回には境界とテストの解析がありません。新版の start --graph で準備してください。")
    current = report["repo"]
    tests, ports = current["tests"], current["ports"]
    return [f"入力の受け渡し{ports['total']}件、うち読み取り未解決{ports.get('unknown',0)}件。"
            f"変更前に参照された値を変更後に読まない候補{len(report['losses'])}件。"
            f"通信{len(current['requests'])}件、数値の区間{len(current['intervals'])}組、"
            f"送受信と後続の条件比較{len(current['guards'])}組。",
            f"テストは静的照合のみ。収録{tests['files']}ファイル、呼び出しを含むテスト{tests['cases']}件（除外指定{tests['skipped']}件）、"
            f"具体的な入力と期待値を結べた検証式{tests['direct']}件。実行結果や経路全体の保証は未確認。", *_test_summary(report)]


def supplements(current):
    tests = current["tests"]
    if tests.get("dynamic") or tests.get("derived"):
        yield (f"動的な読込を経た呼び出し{tests['dynamic']}件。戻り値を加工して調べる式{tests['derived']}件。"
               "経路のみを確認し、直接比較には含めていません。")
    for row in current["intervals"]:
        matched = {"gap":"隙間", "overlap":"重なり", "contiguous":"接続", "unknown":"未確認"}[row["kind"]]
        yield f"区間の生成 {_ref(row['site'])} → 判定 {_ref(row['check'])}　{matched}（式の比較）"
        for w in (row["witness"], row["integerWitness"]):
            if w:
                yield f"  上限 {w['upper']}、次の下限 {w['nextLower']}、入力 {w['input']}。実際の値域は未確認。"
        for t in current["tests"]["subjects"]:
            if t["id"] in (row["owner"],row["consumer"]):
                yield f"  {t['name']} の戻り値を直接比較する検証式 {len(t['checks'])}件。"
    for shape in current["tests"]["shapes"]:
        if shape["checks"] or shape["innerChecks"]:
            yield (f"{shape['name']} の直接比較は外側{shape['checks']}件、再帰処理{shape['innerChecks']}件。"
                   "空配列、入れ子、値がない場合も対象かを確認してください。")
    for t in current["tests"]["subjects"]:
        if t["checks"] or t["slices"]:
            results = Counter(c["expected"] for c in t["checks"])
            yield f"{t['name']}　直接比較 {len(t['checks'])}件。"+ "、".join(
                f"{value[:50]} が{n}件" for value,n in results.items())
        if t["slices"]:
            ids = "・".join(s["id"] for s in t["slices"])
            yield f"  {ids} での利用結果は判定関数のテストでは保証されません。各利用先の観測が必要です。"


def details(report):
    yield from summary(report)
    current = report["repo"]
    yield from supplements(current)
    yield from _test_details(report)
    yield from shared_members.details(report)
    for row in current["tests"].get("observations", []):
        for item in row["items"]:
            yield f"  戻り値の利用候補 {_ref(row['call'])} → {_ref(item['site'])}　{item['expression']}　{item['matcher']}"
    for loss in report["losses"]:
        prev, now = loss["before"], loss["repo"]
        yield (f"{prev['name']} → {now['name']}　{now['field'] or now['index']} "
               f"変更前の参照{len(prev['uses'])}件、変更後0件。{_ref(now['actual'])} → {_ref(now['declared'])}")
    for g in current["guards"]:
        yield f"{g['pair']}　{g['field']}　{g['status']}。入力例{len(g['samples'])}件。各段階を独立に照合。"
    for wire in current["requests"]:
        who = _ref(wire["receiver"]) if wire["receiver"] else "受信先未解決"
        yield f"{wire['name']}　{_ref(wire['site'])} → {who}"
        for f in wire["fields"]:
            guards = [c for c in f["receiver"] if c["kind"] == "guard"]
            yield f"  {f['name']}　送信時の型 {f['type']}、受信側の直接条件 {len(guards)}件。"
            for c in f["sender"] + f["receiver"]:
                yield f"  {_ref(c['site'])}　{c.get('kind','送信条件')}　{c['text']}"
            for use in f["uses"]:
                yield f"  {_ref(use['site'])}　{f['name']} を fetch の取得先に使用。"
        for r in wire["responses"]:
            yield f"  {_ref(r['site'])}　応答の参照 {r['expression']}"
    tests = current["tests"]
    yield f"収録範囲の構文エラー {tests['unparsed']}ファイル。未検出のテストや間接的な検査があり得ます。"
    yield from tests["limitations"]
    for item in current["limitations"]:
        yield f"{item['at']}　{item['reason']}"
    for t in tests["subjects"]:
        yield f"{t['name']}　{_ref(t['declaration'])}　呼出{t['calls']}件、直接比較{len(t['checks'])}件"
        for c in t["checks"]:
            args = ", ".join(c["inputs"])[:90]
            yield f"  {_ref(c['site'])}　入力 ({args})　{c['matcher']}　{c['expected'][:100]}"
