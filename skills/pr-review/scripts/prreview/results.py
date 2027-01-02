"""Read-only review results. Reconcile each source separately before displaying it."""

from collections import Counter

from . import axes, evidence, improvements, intake, nine
from .core import digest, lines, load, require, validated_board

CONFIRMED = "確認済み"
LEGACY = "旧記録・検証なし"
PRACTICE = "練習"
NO_REASON = "旧記録・理由の記録なし"


NO = {"", "なし", "見つからない", None}
SIZES = {
    "コードは変えない": "0行",
    "数行": "1〜9行",
    "数十行": "10〜99行",
    "それ以上": "100行以上",
    "分からない": "未算定",
    "足さなくてよい": "追加不要の見込み",
}


def invoice(b, *, added_test=False):
    if b.get("fix") in NO:
        return "修正案なし。手間は未算定"
    size = b.get("size", "分からない")
    if size == "コードは変えない":
        return "文書のみ。コード変更なし"
    files = {x.rsplit(":", 1)[0] for x in b.get("touch", [])}
    return (
        "実装"
        + SIZES.get(size, size)
        + ("・" + str(len(files)) + "ファイル" if files else "")
        + ("、回帰テスト追加" if added_test and b.get("tests") in ("足さなくてよい", None)
           else "、テスト" + SIZES.get(b.get("tests"), "未算定"))
        + "（見込み）"
    )


def reconcile(label, expected, actual):
    """Check identity and multiplicity, including duplicates with the right total."""
    wanted, seen = Counter(expected), Counter(actual)
    if wanted != seen:
        missing = "、".join(map(str, (wanted - seen).elements())) or "なし"
        extra = "、".join(map(str, (seen - wanted).elements())) or "なし"
        require(False, f"{label}の照合に失敗しました。未掲載 {missing}　重複・余分 {extra}")


def _sources(run, plan, b, info):
    # Do not derive coverage from the candidate groups. Those exclude answered
    # items and some questions, and have no knowledge of aliases or omissions.
    events = lines(run / "review/chat/out.jsonl")
    if info.get("demo"):
        events = lines(run / "review/explain/out.jsonl")
    findings, keys, checks, restored, aliases = {}, {}, {}, {}, {}
    versions = set()
    for e in events:
        kind = e["t"]
        if kind == "check":
            checks[e["id"]] = e
        if kind not in ("finding", "alias"):
            continue
        key, i = e["key"], e["id"]
        require(keys.setdefault(key, i) == i, f"指摘の対応先が重複しています。{key}")
        if kind == "alias":
            require(i in findings and findings[i]["sha"] == e["sha"] and
                    findings[i]["key"] != key, f"重複の統合先が不正です。{key}")
            aliases[key] = i
            continue
        require(key not in aliases and (i not in findings or findings[i]["key"] == key),
                f"指摘IDに異なる提出があります。{i}")
        findings[i] = e
        versions.add((i, e["sha"]))
        if e.get("restored"):
            source = e["restored"]
            require(source not in restored, f"復帰先が複数あります。{source}")
            restored[source] = (i, e["reason"])
    reconcile("指摘の原本", ((k, v["sha"]) for k, v in findings.items()),
              ((k, v["sha"]) for k, v in b["X"].items() if v["kind"] in intake.FINDS))
    for row in lines(run / "verification.jsonl"):
        require((row["item"], row["sha"]) in versions,
                f"検証結果に対応する指摘がありません。{row['item']}")
    omitted = [x for w in lines(run / "work.jsonl") for x in w.get("omitted", [])]
    qids = [f"問い{i+1}" for i in range(len(plan["questions"]))]
    tids = [f"T{i+1}" for i in range(len(omitted))]
    reconcile("機械の問い", qids, checks.keys())
    require(set(restored) <= set(qids + tids), "復帰元の記録が見つかりません。")
    return findings, keys, checks, restored, aliases, dict(zip(tids, omitted))


def _question(key, q, check, keys, restored):
    result, note = check["result"], check.get("note", "").strip()
    links = check.get("findings", [])
    require(result in intake.WHAT and not check.get("flaws") and
            all(k in keys for k in links), f"{key} の回答か対応先が不正です。")
    if result == "反例あり":
        require(links, f"{key} に対応する指摘がありません。")
    else:
        require(note and (result != "反例なし" or not links), f"{key} の理由か対応先が不正です。")
    target, why = restored.get(key, (None, None))
    return dict(id=key, title=q["title"], fact=q.get("fact", ""), result=result,
                reason=note, findings=list(dict.fromkeys(keys[k] for k in links)),
                restored_to=target, restored_reason=why)


def _omission(key, entry, restored, legacy):
    if isinstance(entry, str):
        require(legacy, f"候補外の理由がありません。{key}")
        entry = dict(title=entry, note=NO_REASON, refs=[])
    require(entry["title"].strip() and entry["note"].strip(), f"候補外の題か理由がありません。{key}")
    target, why = restored.get(key, (None, None))
    return dict(id=key, title=entry["title"], reason=entry["note"], refs=entry["refs"],
                restored_to=target, restored_reason=why)


def regression(proof):
    """Only carry the observed assertion, never a proposed case or raw runner output."""
    if not proof or proof["state"] != evidence.CONDITIONAL:
        return None
    test = proof["proof"].get("jest")
    if not test or test.get("red") is not True:
        return None
    return {k: test[k] for k in ("red", "added", "test", "name", "expected", "received")}


def _finding(event, proof, task, decision, fallback):
    body = event["body"]
    state = proof["state"] if proof else fallback
    category = CONFIRMED if state in evidence.CONFIRMED else state
    if proof:
        require(proof["reason"].strip(), f"検証の理由がありません。{event['id']}")
    case = regression(proof)
    row = dict(id=event["id"], key=event["key"], version=event["sha"], kind=body["kind"],
               title=body["title"], condition=body.get("when"), impact=body.get("brief"),
               refs=body.get("refs", []), unsure=body.get("unsure"), fix=body.get("fix"),
               category=category, state=state, decision=decision,
               effort=invoice(body, added_test=bool(case and case["added"])),
               sequence=body.get("happens") or body.get("now"), undecided=body.get("undecided"),
               reason=proof["reason"] if proof else None,
               evidence=evidence.show(proof) if proof else None)
    if proof and proof["proof"].get("mockGuard", {}).get("blocked"):
        row["mockBlocked"] = True
    if case:
        row["regression"] = case
    elif state == evidence.UNKNOWN and proof and proof["proof"].get("jest", {}).get("red"):
        observed = proof["proof"]["jest"]
        row["observation"] = (f"Jest RED（未確認）　テスト上の期待 {observed['expected']}、"
                              f"観測 {observed['received']}")
    if task:
        row.update(stage=task["stage"], priority=task["priority"], setup=task["setup"])
    return row


def build(run):
    require((run / "done.json").exists(),
            "候補が未確定です。status で残りを確認し、finish で確定してください。")
    info = load(run / "source.json")
    demo = info.get("demo")
    sealed = False if demo else intake.verify_receipt(run)
    path = run / "input/plan.json"
    expected = info.get("artifacts", {}).get("plan.json")
    require(not expected or digest(path.read_bytes()) == expected, "入力の解析記録が変わっています。")
    plan = load(path)
    if "graph" in plan and "extraction" not in plan:
        # Extracted runs check both plan and graph in intake.current below.
        from .graph import check_file
        check_file(run, info)
    b = validated_board(run)
    findings, keys, checks, restored, aliases, omitted = _sources(run, plan, b, info)
    declared = load(run / "done.json").get("n")
    if declared is not None:
        require(declared + len(restored) == b["n"], "確定時の件数と復帰分の合計が一致しません。")
    require(not b["stop"] and intake.current(run)["ready"], "提出記録に未処理の項目があります。status で確認してください。")
    require(info.get("nchecks", len(checks)) == len(checks), "機械の問いの件数が一致しません。")
    tracked = evidence.policy(run)
    require(not sealed or tracked or intake.legacy_format(info), "検証形式の記録がありません。")
    proofs = evidence.history(run, b) if tracked else {}
    tasks = improvements.tasks(run, b, proofs)
    by_item = {x["item"]: x for x in tasks}
    decisions = {i: dict(action=a["action"], words=a["words"])
                 for a in b["answered"] for i in a["指摘"]}
    fallback = PRACTICE if demo else evidence.PENDING if tracked else LEGACY
    rows = [_finding(e, proofs.get(i), by_item.get(i), decisions.get(i), fallback)
            for i, e in findings.items()]
    rank = {x["item"]: n for n, x in enumerate(tasks)}
    rows.sort(key=lambda row: rank.get(row["id"], len(tasks)))
    questions = [_question(f"問い{n}", q, checks[f"問い{n}"], keys, restored)
                 for n, q in enumerate(plan["questions"], 1)]
    notes = [_omission(k, v, restored, intake.legacy_format(info)) for k, v in omitted.items()]
    merged = [dict(key=k, target=i, reason="提出内容が同一") for k, i in aliases.items()]
    reconcile("提出キー", keys.items(), [(r["key"], r["id"]) for r in rows] +
              [(a["key"], a["target"]) for a in merged])
    reconcile("検証結果", ((i, e["sha"]) for i, e in proofs.items()),
              ((r["id"], r["version"]) for r in rows if r["evidence"]))
    reconcile("未確認の改善課題", (t["item"] for t in tasks),
              (r["id"] for r in rows if r["category"] == evidence.UNKNOWN))
    reconcile("復帰先", ((k, v[0]) for k, v in restored.items()),
              ((r["id"], r["restored_to"]) for r in questions + notes if r["restored_to"]))
    pending = [r["id"] for r in rows if r["state"] == evidence.PENDING]
    counts = Counter(r["category"] for r in rows)
    totals = dict(candidates=len(rows), confirmed=counts[CONFIRMED],
                  unconfirmed=counts[evidence.UNKNOWN], refuted=counts[evidence.REFUTED],
                  pending=len(pending), legacy=counts[LEGACY], demo=counts[PRACTICE],
                  questions=len(questions), aliases=len(merged), omitted=len(notes),
                  restored=len(restored), excluded=sum(not r["restored_to"] for r in notes))
    require(totals["candidates"] == sum(totals[k] for k in
            ("confirmed", "unconfirmed", "refuted", "pending", "legacy", "demo")),
            "指摘の検証状態を集計できません。")
    data = dict(run=run.name, title=info["title"], head=info.get("head"), sealed=sealed,
                change=(b["about"] or {}).get("change", ""), files=info.get("nfiles"),
                excluded=info.get("excluded", 0), complete=not pending, missing=pending, counts=totals, findings=rows,
                questions=questions, omitted=notes, aliases=merged)
    expected_ids = dict(findings=list(findings), questions=list(checks),
                        omitted=list(omitted), aliases=list(aliases))
    if "extraction" in plan or "impact" in plan:
        work = lines(run / "work.jsonl")
        data.update(axes.report(plan, work, keys, intake.EMPTY_REASON))
        expected_ids["consultations"] = [c for row in work for c in row.get("consultations", {})]
    if "extraction" in plan:
        expected_ids["reviews"] = [card["id"] for card in plan["extraction"]["cards"]]
        if nine.enabled(plan):
            data.update(nine.report(plan, work, keys, intake.EMPTY_REASON))
            expected_ids["views"] = nine.ids(plan)
            view_counts(data)
        if "evidenceVersion" in plan:
            from . import evidence_steps
            data.update(evidence_steps.report(plan, work))
            expected_ids["evidenceSteps"] = [item["id"] for k in plan["evidenceSteps"] for item in k["items"]]
    if "impact" in plan:
        if index := plan["impact"].get("jsx"):
            expected_ids["comparisons"] = [r["id"] for r in index["comparisons"]]
            expected_ids["references"] = [r["id"] for r in index["references"]]
        expected_ids["assessments"] = [g["id"] + k for g in plan["impact"]["groups"] for k in axes.AXES]
    verify_ids(data, expected_ids)
    return data


def verify_ids(data, expected):
    for key, ids in expected.items():
        field = "key" if key == "aliases" else "id"
        reconcile(key, ids, (row[field] for row in data[key]))
        if key == "views":
            require(ids == [row["id"] for row in data[key]], "観点別の記録順が一致しません。")


def view_counts(data):
    progress = data["viewProgress"]
    rows = data["views"]
    counts = Counter(row["result"] for row in rows)
    require(not progress["missing"] and progress["expected"] == progress["recorded"] == len(rows)
            and counts.keys() <= {"論点", "未確認", "懸念なし", "対象外"}
            and counts == Counter(progress["outcomes"]), "観点別の記録と集計が一致しません。")
    return counts


def view_text(row):
    text = f"{row['id']} {nine.display_label(row['label'])}　{row['note']}"
    if row["targets"]:
        text += "　対応 " + "、".join(row["targets"])
    refs = row["refs"]
    if refs:
        text += "　根拠 " + refs[0] + (f" ほか{len(refs) - 1}件" if len(refs) > 1 else "")
    return text


def note_text(row):
    if "result" in row:
        label = "要調査" if row["result"] == "未確認" else row["result"]
        parts = [f"{label}　{row['id']}　{row['title']}"]
        if row["fact"]:
            parts.append("確認対象　" + row["fact"])
        if row["findings"]:
            parts.append("対応　" + "、".join(row["findings"]))
    else:
        parts = [f"{row['id']}　{row['title']}"]
        if row["refs"]:
            parts.append("根拠　" + "、".join(row["refs"]))
    if row["reason"]:
        parts.append("理由　" + row["reason"])
    if row["restored_to"]:
        parts.append(f"候補に復帰 → {row['restored_to']}　{row['restored_reason']}")
    return "\n  ".join(parts)


def finding_text(row):
    parts = [f"【{row['id']}】{row['title']}"]
    if row.get("priority"):
        parts.append("調査の優先度　" + row["priority"])
    for label, key in (("条件", "condition"), ("影響", "impact"), ("未決事項", "undecided"),
                       ("要確認", "unsure")):
        if row.get(key) not in (None, "", "なし"):
            parts.append(label + "　" + row[key])
    if row["refs"]:
        parts.append("根拠　" + "、".join(row["refs"]))
    if row["state"] == evidence.UNKNOWN:
        if row.get("observation"):
            parts.append(row["observation"])
        reason = row["reason"].removesuffix("　次に必要な準備　" + row["setup"])
        parts.extend(["未確認の理由　" + reason, "次の準備　" + row["setup"]])
    elif row["evidence"]:
        parts.append("検証　" + row["evidence"])
    if row["category"] == CONFIRMED:
        if row["sequence"]:
            parts.append("経緯　" + row["sequence"])
        if row["fix"]:
            parts.append(f"修正案　{row['fix']}　{row['effort']}")
    if row["decision"]:
        parts.append("本人の判断　{action}　{words}".format(**row["decision"]))
    return "\n  ".join(parts)


def render(data):
    """Use one document for text and JSON. Never print just the first N records."""
    n = data["counts"]
    out = [f"{data['run']}　{data['title']}", data["change"]]
    if data["head"]:
        out.append(f"対象 {data['head'][:10]}　変更 {data['files']}ファイル　収録外 {data['excluded']}件")
    if not data["sealed"] and not n["demo"]:
        out.append("旧記録。保存時の照合情報がないため、残っている記録の範囲で照合しました。")
    out.extend([
        "候補 {candidates}件（重複を除く）　確認済み {confirmed}件　未確認 {unconfirmed}件　"
        "反証済み {refuted}件　検証前 {pending}件".format(**n),
        "候補外 {excluded}件　重複 {aliases}件　機械の問い {questions}件　復帰 {restored}件".format(**n),
    ])
    if n["demo"] or n["legacy"]:
        out.append("練習 {demo}件　旧記録・検証なし {legacy}件".format(**n))
    if data["missing"]:
        out.append("処理結果なし　" + "、".join(data["missing"]) + "。検証が必要です。")
    if n["unconfirmed"]:
        out.append("未確認の改善課題は不具合の確定前です。コメント案の対象外です。")

    emitted = {key: [] for key in ("findings", "questions", "omitted", "aliases")}

    def section(group, title, rows, formatter):
        if rows:
            out.append(f"\n■ {title}（{len(rows)}件）")
        for row in rows:
            item = row["key" if group == "aliases" else "id"]
            text = formatter(row)
            require(item in text, f"一覧に識別子がありません。{item}")
            out.append(text)
            emitted[group].append(item)

    for category in (evidence.PENDING, evidence.UNKNOWN, CONFIRMED, evidence.REFUTED, LEGACY, PRACTICE):
        section("findings", category, [x for x in data["findings"] if x["category"] == category],
                finding_text)
    section("omitted", "候補外", [x for x in data["omitted"] if not x["restored_to"]], note_text)
    section("omitted", "候補外から復帰", [x for x in data["omitted"] if x["restored_to"]], note_text)
    section("aliases", "重複の統合先", data["aliases"],
            lambda r: "{key} → {target}　{reason}".format(**r))
    section("questions", "機械の問いと回答", data["questions"], note_text)
    if "impact" in data:
        emitted["assessments"] = []
        out.append("\n" + data["impact"]["summary"])
        out.extend(axes.warnings(data["impact"]["gaps"]))
    if "extraction" in data:
        emitted["reviews"] = []
        coverage = data["extraction"]["coverage"]
        out.append(f"\n抽出カード {len(data['reviews'])}件　変更 {coverage['files']}ファイル"
                   f"（追加 {coverage['added']}行、削除 {coverage['deleted']}行）。"
                   f"解析の未解決 {coverage['gaps']}件、未割当 {coverage['unassigned']}件。")
        if "dryShapes" in coverage:
            out.append(f"DRYの構文比較 {coverage['dryShapes']}組。全箇所は context {data['run']} dry で確認できます。")
        scope = (f"{data['viewProgress']['axisCount']}観点はカードと問いごとに記録します。"
                 if "viewProgress" in data else "判定はカード単位です。")
        out.append(f"{scope}元の資料は context {data['run']} ledger、"
                   f"各カードの根拠は context {data['run']} E番号 で確認できます。")
    if "evidenceProgress" in data:
        ep = data["evidenceProgress"]
        rows = data["evidenceSteps"]
        require(len(rows)==ep["recorded"]==ep["expected"], "根拠の受理件数が一致しません。")
        out.append(f"根拠の回答 {ep['recorded']}/{ep['expected']}件　未確認 {ep['outcomes'].get('未確認',0)}件。"
                   f"全回答と引用は pr-review list {data['run']} --json に記録しています。")
        emitted["evidenceSteps"] = []
        for result in ("論点","未確認"):
            section("evidenceSteps", "根拠・"+result, [r for r in rows if r["result"]==result],
                    lambda r:f"{r['id']} {r['owner']}/{r['axis']}　{r['title']}　{r['note']}")
        reconcile("根拠の明細", (r["id"] for r in rows if r["result"] in ("論点","未確認")), emitted.pop("evidenceSteps"))
    if "viewProgress" in data:
        progress = data["viewProgress"]
        counts = view_counts(data)
        title = f"{progress['axisCount']}観点"
        out.append(f"\n{title}の記録 {progress['recorded']}/{progress['expected']}件　"
                   f"論点 {counts['論点']}件、未確認 {counts['未確認']}件、"
                   f"懸念なし {counts['懸念なし']}件、対象外 {counts['対象外']}件。")
        out.append(f"懸念なし・対象外は件数のみ表示します。全件の理由と根拠は pr-review list {data['run']} --json で確認できます。")
        emitted["views"] = []
        for outcome in ("論点", "未確認"):
            section("views", title + "・" + outcome,
                    [r for r in data["views"] if r["result"] == outcome], view_text)
        details = (r["id"] for r in data["views"] if r["result"] not in ("懸念なし", "対象外"))
        reconcile(title + "の明細", details, emitted.pop("views"))
    if "consultations" in data:
        emitted["consultations"] = []
        section("consultations", "設計相談（対応要否と時期は相談）", data["consultations"],
                lambda r: f"{r['id']}　{r['text']}　関連 " + "、".join(r["sources"]))
    if "extraction" in data:
        for result in axes.RESULTS:
            section("reviews", "カード・" + result,
                    [r for r in data["reviews"] if r["result"] == result],
                    lambda r: f"{r['id']} {r['file']}　{r['reason']}"
                    + ("　" + "、".join(r["targets"]) if r["targets"] else ""))
    if "impact" in data:
        if "jsx" in data:
            emitted.update(comparisons=[], references=[])
            out.append(data["jsx"]["summary"])
            for result in axes.RESULTS:
                section("comparisons", "比較・" + result,
                        [r for r in data["comparisons"] if r["result"] == result],
                        lambda r: f"{r['entry']} {r['id']}　{r['reason']}　" + "、".join(r["targets"]))
            section("references", "参考（判定対象外）", data["references"],
                    lambda r: f"{r['id']}　{r['reason']}")
            out.append(f"比較の両側の根拠は context {data['run']} R番号 または V番号で確認できます。")
        for result in axes.RESULTS:
            section("assessments", "観点別の判断・" + result,
                    [r for r in data["assessments"] if r["result"] == result],
                    lambda r: f"{r['id']} {nine.display_label(r['axis'])}　" + "、".join(r["targets"]) +
                    f"　{r['reason']}　" + "、".join(r["refs"]))
    verify_ids(data, emitted)
    out.append(f"\n全件照合　掲載漏れ 0件　処理結果なし {n['pending']}件")
    return "\n".join(out)
