"""One user decision per displayed scope. Only explicit user actions reach the draft queue."""

import re

from . import evidence, improvements, results
from .core import board, lines, log, Problem, require, store_dir, code_root, validated_board
from .intake import current, FINDS, verify_receipt
from .prepare import describe
from .snapshot import SENSITIVE

ACTIONS = {
    "fix": "直してほしい",
    "ask": "作者に聞く",
    "tip": "Tips",
    "skip": "出さない",
    "hold": "保留",
}
ELIGIBLE = {ACTIONS[k] for k in ("fix", "ask", "tip")}


def action_code(action):
    v = ACTIONS.get(action, action)
    require(v in board.ACT, "fix / ask / tip / skip / hold から選んでください。")
    return v


def first_text(item, view, related=0, *, comparison_missing=False):
    """Give one decision enough context without opening a second, detailed view."""
    b = item["body"]
    version = board.rel_(b)
    if b.get("before_answer") == "いいえ":
        version = "今回から" + {"含まれる": "。目的に含まれる", "含まれない": "。目的外"}.get(
            b.get("scope"), "。範囲は未確認"
        )
    head = b.get("title", item["id"])
    fields = [f"【{view}・{item['id']}】{head}"]
    seen = {head}

    def add(label, value):
        if value not in results.NO and value not in seen:
            fields.append(label + "　" + value)
            seen.add(value)

    add("実害", b.get("brief") or b.get("trouble"))
    add("前提", b.get("premise"))
    # Older submissions contain free text. Only number steps explicitly separated
    # by the reviewer, so a quoted sentence or a code example stays intact.
    sequence = b.get("now") if item["kind"] == "抜け" else b.get("happens")
    if sequence not in results.NO and sequence not in seen:
        steps = [s.strip() for s in sequence.split(" → ")]
        if len(steps) > 1 and all(steps):
            fields.append("起きる順番")
            fields.extend(f"{n}. {step}" for n, step in enumerate(steps, 1))
            seen.update(steps)
        else:
            add("今の動き" if item["kind"] == "抜け" else "起きること", sequence)
    add("困ること", b.get("trouble"))
    add("条件", b.get("when"))
    fields.append(("変更（資料上の見立て）　" if comparison_missing else "変更　") + version)
    add("変更前", b.get("before_why"))
    add("目的との関係", b.get("purpose"))
    add("未決事項", b.get("undecided"))
    add("要確認", b.get("decide"))
    add("戻し方", b.get("recover"))
    add("未確認", b.get("unsure"))
    add("修正案", b.get("fix"))
    fields.append("手間　" + results.invoice(b))
    add("修正時の注意", b.get("risk"))
    if related:
        fields.append(
            f"関連する指摘がほかに{related}件あります。この回答の対象は {item['id']} だけです。"
        )
    return "\n".join(fields)


def decisions(b):
    return {i: x for x in b["answered"] for i in x["指摘"]}


def ordered(b):
    """The cluster is a reading aid. A different finding never silently inherits a decision."""
    for q in b["open"] + b["like"]:
        if q["種類"] in FINDS:
            for x in board.vis(q, True):
                yield q, x


def title(b, i):
    x = b["X"][i]
    return x["body"].get("title") or board.title(x["text"])


def require_complete(run):
    require(
        (run / "done.json").exists(),
        "指摘を準備中です。status で残りを確認し、finish で確定してください。",
    )


def proofs(run, b):
    return evidence.history(run, b) if evidence.policy(run) else None


def receipt(row):
    return {k: row[k] for k in ("id", "tool_version", "state")}


def current_view(v, records):
    if records is None:
        return True
    return all(
        (row := records.get(x["id"])) and row["state"] in evidence.CONFIRMED
        and v.get("verification") == receipt(row)
        for x in v["ids"]
    )


def ready(b, records):
    candidates = list(ordered(b))
    if records is None:
        return candidates
    pending = [x["id"] for _, x in candidates if x["id"] not in records]
    require(not pending, "先に全候補の事実確認が必要です。" + "、".join(pending[:12])
            + "　evidence で確認し、probe で検証してください。")
    # All candidates have an attempt. Only positive evidence grants a view.
    return [(q, x) for q, x in candidates if records[x["id"]]["state"] in evidence.CONFIRMED]


def with_notice(run, b, records, text):
    # Never persist a queue snapshot with a view. A later probe on another
    # item must update the notice without invalidating this answer.
    notice = improvements.notice(run, improvements.tasks(run, b, records))
    if not notice:
        return text
    count = sum(evidence.state(records.get(x["id"])) in evidence.CONFIRMED for _, x in ordered(b))
    return f"確認済み・未回答 {count}件　{notice}\n\n{text}"


def remaining_observations(c):
    return [
        (f"T{i}", x)
        for i, x in enumerate(c["omitted"], 1)
        if isinstance(x, str) and f"T{i}" not in c["restored"]
    ]


def unresolved_groups(b, c):
    return [
        q
        for q in b["open"]
        if q["種類"] not in FINDS and q["代表"].removeprefix("chat:") not in c["restored"]
    ]


def status(run):
    if (run / "done.json").exists():
        verify_receipt(run)
    c = current(run)
    b = validated_board(run)
    answers = decisions(b)
    open_items = list(ordered(b))
    unresolved = unresolved_groups(b, c)
    held = sum(a["action"] == "保留" for a in answers.values())
    excluded = sum(f"T{n}" not in c["restored"] for n, _ in enumerate(c["omitted"], 1))
    records = proofs(run, b)
    states = ([evidence.state(records.get(x["id"])) for _, x in open_items]
              if records is not None else [])
    # Unconfirmed and refuted items have neither an answer nor a question.
    unanswered = len(open_items) - states.count(evidence.UNKNOWN) - states.count(evidence.REFUTED)
    result = [describe(run)]
    if "reviews" in c:
        counts = c["review_counts"]
        reviewed = sum(counts.values())
        total = reviewed + len(c["reviews"])
        result.append(f"カード判定 {reviewed}/{total}件　論点 {counts.get('論点', 0)}件、"
                      f"未確認 {counts.get('未確認', 0)}件、対象外 {counts.get('対象外', 0)}件、"
                      f"設計相談 {c['consultations']}件。")
    if "evidenceProgress" in c:
        ep = c["evidenceProgress"]
        result.append(f"根拠の回答 {ep['recorded']}/{ep['expected']}件　未確認 {ep['outcomes'].get('未確認',0)}件。")
    if "viewProgress" in c:
        progress = c["viewProgress"]
        result.append(f"{progress['axisCount']}観点の記録 {progress['recorded']}/{progress['expected']}件　"
                      f"うち未確認 {progress['outcomes'].get('未確認', 0)}件。")
    if not (run / "done.json").exists():
        result.append(
            "受付中。" + ("finish に進めます。" if c["ready"] else "まだ確認が必要です。")
        )
        if c.get("stepPending"):
            result.append(f"次の対象 {c['stepPending']}　pr-review brief {run.name} で再表示。")
        elif not c["about"]:
            result.append("未提出　変更の概要と前提")
        for key, label in (
            ("remaining", "未確認の差分"),
            ("reviews", "未判定のカード"),
            ("questions", "未回答の問い"),
            ("groups", "8観点が未提出の組"),
            ("comparisons", "未判定の比較"),
            ("pending", "入力不備"),
        ):
            if c.get(key):
                if "stepPending" in c and key in ("reviews", "questions"):
                    result.append(f"{label} {len(c[key])}件")
                else:
                    result.append(label + "　" + "、".join(c[key]))
    result.append(
        f"未回答 {unanswered}件、保留 {held}件、判断済み {len(answers) - held}件、"
        f"未確認の論点 {len(unresolved)}件、候補外 {excluded}件。"
    )
    if c["notes"]:
        result.append(
            f"候補外の確認メモ {len(c['notes'])}件（未確認を含む）。list で参照できます。"
        )
    if b["stop"]:
        result.append("中断した担当があるため確認範囲は部分的です。")
    if records is not None and (run / "done.json").exists():
        stalled = sum(evidence.unfinished(records.get(x["id"])) for _, x in open_items)
        result.append(f"検証前 {states.count(evidence.PENDING)}件、未確認 {states.count(evidence.UNKNOWN)}件"
                      f"（うち検証で結論が出ていないもの {stalled}件）、"
                      f"反証済み {states.count(evidence.REFUTED)}件。evidence {run.name} で根拠を確認。")
        tasks = improvements.tasks(run, b, records)
        if tasks:
            result.append(improvements.notice(run, tasks))
        result.append(f"すべての結果と照合状況　pr-review list {run.name}")
    return "\n".join(result)


def summary(run):
    return results.render(results.build(run))


def choose_item(run, target, action, words):
    """Record one explicit choice, without creating a question or answering any peer."""
    require(words.strip() and not SENSITIVE.search(words.encode()), "本人の発言を記録してください。")
    result = results.build(run)
    require(result["complete"], "まだ検証前の指摘があります。" + "、".join(result["missing"]))
    item = next((r for r in result["findings"] if r["id"] == target), None)
    require(item and item["category"] in (results.CONFIRMED, results.PRACTICE),
            "確認済みの指摘IDを1件指定してください。未確認・反証済み・候補外は選べません。")
    require(not item["decision"], "判断済みです。変更する場合は change を使ってください。")
    b = validated_board(run)
    q, x = choose(run, b, target)
    shown = dict(id=target, sha=x["sha"], q=q["q"])
    records = proofs(run, b)
    if records is not None:
        shown["verification"] = receipt(records[target])
    label = action_code(action)
    board.save(store_dir(run), label, words, [shown], direct=True)
    return f"{target} の判断を記録しました（{label}）。投稿はしていません。"


def choose(run, b, target):
    records = proofs(run, b)
    rows = ready(b, records)
    if target is None:
        later = {(x["id"], x["sha"]): n for n, x in enumerate(lines(run / "later.jsonl"), 1)}
        return min(
            rows,
            key=lambda pair: later.get((pair[1]["id"], pair[1]["sha"]), 0),
            default=(None, None),
        )
    if target.startswith("V"):
        view = board.views(store_dir(run)).get(target)
        require(
            view and len(view["ids"]) == 1 and current_view(view, records),
            "表示番号に対応する指摘が特定できません。指摘IDを使ってください。",
        )
        ref = view["ids"][0]
        require(
            ref["id"] in b["X"] and ref["sha"] == b["X"][ref["id"]]["sha"],
            "指摘の版が変わっています。",
        )
        target = ref["id"]
    for q, x in rows:
        if x["id"] == target:
            return q, x
    if records is not None and target in records and records[target]["state"] in evidence.BLOCKED:
        raise Problem(evidence.show(records[target]) + "　再調査は evidence を確認してください。")
    raise Problem(
        "未回答の指摘が見つかりません。list で確認してください。判断済みなら inspect が使えます。"
    )


def detail_text(run, b, i):
    item = b["X"][i]
    require(item["kind"] in FINDS, "指摘を選択してください。")
    body = item["body"]
    # Keep internal weight and unrelated author metadata out of the human-facing text.
    main = [line for line in item["text"].splitlines() if not line.startswith("重さ：")]
    main.append("補助情報　" + board.cost(body, code_root(run)))
    records = proofs(run, b)
    if records is not None:
        main.insert(0, "検証　" + evidence.show(records.get(i)))
    return "\n".join(main)


def present(run, target=None, *, more=False):
    require_complete(run)
    b = validated_board(run)
    q, x = choose(run, b, target)
    if q is None:
        msg = "未回答の指摘はありません。"
        if list(ordered(b)):
            msg = "今提示できる指摘はありません。未確認の原因と再調査の一覧を確認してください。"
        return msg + "\n" + summary(run)
    i = x["id"]
    item = b["X"][i]
    base = store_dir(run)
    history = board.views(base)
    v = board.next_view(base)
    records = proofs(run, b)
    row = records[i] if records is not None else None
    others = sum(p["id"] != i and (records is None or records[p["id"]]["state"] in evidence.CONFIRMED)
                 for p in q["指摘"])
    if more:
        text = f"【{v}・{i}】\n" + detail_text(run, b, i)
    else:
        text = first_text(item, v, others, comparison_missing=bool(
            row and row["proof"].get("comparison") == "比較不可"))
        if row:
            text = "検証　" + evidence.show(row) + "\n" + text
    if not history:
        text = board.intro(b) + "\n\n" + text
    deferred = next(
        (e for e in reversed(lines(run / "later.jsonl")) if e["id"] == i and e["sha"] == x["sha"]),
        None,
    )
    if deferred and deferred.get("note"):
        text += "\n追加で知りたい点　" + deferred["note"]
    if item.get("flaws"):
        text += "\n入力に不備があります。内容を確認してください。"
    correction = next(
        (
            e
            for e in reversed(lines(run / "review" / i.rsplit("-", 1)[0] / "out.jsonl"))
            if e.get("id") == i and e.get("reason")
        ),
        None,
    )
    if correction:
        text = "新しく分かったこと　" + correction["reason"] + "\n" + text
    elif q.get("聞き直す理由"):
        text += "\n" + q["聞き直す理由"]
    if q.get("似た答え"):
        text += "\n関連あり。これは未回答です。"
    # One view binds to one ID. Only an explicit multi-view answer can cover more.
    a = {**q, "代表": i, "指摘": [x]}
    board.note_view(base, a, more, text=text, number=v, verification=receipt(row) if row else None)
    return with_notice(run, b, records, text)


def later(run, view, note):
    """Put this question at the end of the active round. Do not create a human choice."""
    require_complete(run)
    v = board.views(store_dir(run)).get(view)
    require(v and len(v["ids"]) == 1, "表示を1つ選んでください。")
    require(
        len(note) <= 300 and not SENSITIVE.search(note.encode()), "追記は300字以内にしてください。"
    )
    _, x = choose(run, validated_board(run), view)
    log(run / "later.jsonl", dict(id=x["id"], sha=x["sha"], view=view, note=note))
    return "追加説明待ちにしました。回答は付けていません。"


def active(run, action, value, words, only=None):
    require_complete(run)
    b = validated_board(run)
    require(
        words.strip() and not SENSITIVE.search(words.encode()), "本人の発言を記録してください。"
    )
    if action == "void":
        board.void(store_dir(run), code_root(run), value, words)
    elif action == "change":
        board.change(store_dir(run), code_root(run), value, action_code(only), words)
    else:
        views = board.views(store_dir(run))
        keys = value.split(",")
        require(keys and all(k in views for k in keys), "表示番号を確認してください。")
        records = proofs(run, b)
        require(all(current_view(views[k], records) for k in keys),
                "検証結果が変わりました。next で確認してから回答してください。")
        ready(b, records)
        require(
            all(views[k].get("mode") != "list" for k in keys),
            "題だけの一覧には回答できません。next で対象を開いてください。",
        )
        board.answer(store_dir(run), code_root(run), value, action_code(action), words, only=only)
    return status(run)


def compare(run, target):
    """Each alternative retains a visible ID, separate cost and independent choice."""
    require_complete(run)
    b = validated_board(run)
    q, x = choose(run, b, target)
    allowed = {r["id"] for _, r in ready(b, proofs(run, b))}
    subset = [r for r in board.vis(q, True) if r["id"] in allowed]
    texts = [present(run, x["id"]) for x in subset]
    return "\n\n".join(texts)


def _consultation(run, key):
    """Resolve the saved topic, including the precise views that raised it."""
    from .nine import display_label
    data = results.build(run)
    topic = next((row for row in data.get("consultations", []) if row["id"] == key), None)
    require(topic, "設計相談のIDがありません。")
    parts = [f"【{run.name}/{key}】設計相談", topic["text"]]
    # New reviews have individual view references. Earlier ones link directly
    # to a card, impact axis or comparison, without a separate view ledger.
    groups = ("views",) if "views" in data else ("reviews", "assessments", "comparisons")
    for group in groups:
        for row in data.get(group, []):
            if key not in row["targets"]:
                continue
            label = display_label(row.get("label", row.get("axis", "")))
            reason = row["note"] if group == "views" else row["reason"]
            parts.append(f"{row['id']} {label}　{row['result']}　{reason}")
            if row["refs"]:
                parts.append("根拠　" + "、".join(row["refs"]))
    return "\n".join(parts)


def inspect(run, i):
    if i.startswith("相談"):
        return _consultation(run, i)
    if i.startswith(("T", "問い")) and (run / "done.json").exists():
        data = results.build(run)
        rows = data["omitted" if i.startswith("T") else "questions"]
        row = next((r for r in rows if r["id"] == i), None)
        require(row, "指定のメモは未登録です。")
        return results.note_text(row)
    if i.startswith(("T", "問い")):
        c = current(run)
        if i in c["notes"]:
            x = c["notes"][i]
            return f"【{i}・{x['status']}】{x['title']}\n{x['fact']}\n{x['note']}"
        remaining = dict(remaining_observations(c))
        require(i in remaining, "指定のメモは未登録です。")
        return f"【{i}・対象外】{remaining[i]}"
    b = validated_board(run)
    require(i in b["X"], "指摘IDがありません。")
    return detail_text(run, b, i)


def stats(run):
    b = validated_board(run)
    s = board.stats(store_dir(run))
    confirmed = [a for a in b["answered"] if a["action"] != "保留"]
    s["現在の確定回答数"] = len({x["a"] for x in confirmed})
    s["現在の確定指摘数"] = sum(len(x["指摘"]) for x in confirmed)
    remaining = list(ordered(b))
    s["未回答指摘数"] = len(remaining)
    s["保留指摘数"] = sum(len(x["指摘"]) for x in b["answered"] if x["action"] == "保留")
    records = proofs(run, b)
    if records is not None:
        from collections import Counter
        states = Counter(evidence.state(records.get(i)) for i, x in b["X"].items() if x["kind"] in FINDS)
        s["検証状態"] = dict(states)
        s["未回答指摘数"] = sum(
            evidence.state(records.get(x["id"])) not in (evidence.UNKNOWN, evidence.REFUTED)
            for _, x in remaining
        )
        s["未確認の改善課題数"] = len(improvements.tasks(run, b, records))
        s["検証情報"] = evidence.budget(run)
    s["時間の範囲"] = "旧形式の初回表示から記録まで。個別IDの指定は計時対象外。"
    return s


def _inline(value):
    """Fence literal values even when the assertion itself contains Markdown."""
    text = str(value).replace("\n", "\\n").replace("\r", "\\r")
    fence = "`" * (1 + max(map(len, re.findall(r"`+", text)), default=0))
    if not text:
        return '`""`'
    padding = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{padding}{text}{padding}{fence}"


def _regression_request(case, plan):
    basis = plan["basis"].removeprefix("repo/")
    source = ("PR の説明（" + basis.split(":", 1)[1] + "行目）"
              if plan["basis"].startswith("desc.md:") else _inline(basis))
    test = _inline(case["name"])
    if case["added"]:
        request = f"この挙動を修正し、回帰テストに {test} のケースを追加していただけますか？"
    else:
        request = f"既存の {_inline(case['test'])} の {test} が通るよう、実装を修正していただけますか？"
    return (
        f"手元の Jest で再現しました（{_inline(plan['condition'].rstrip('。'))}）。"
        f"{source}に基づく期待値は {_inline(case['expected'])} で、実際は {_inline(case['received'])} でした。"
        + "\n" + request
    )


def selected(run):
    require_complete(run)
    b = validated_board(run)
    pending = decisions(b)
    result = {}
    records = proofs(run, b)
    for i, a in pending.items():
        if a["action"] not in ELIGIBLE:
            continue
        body = b["X"][i]["body"]
        if records is not None:
            require(i in records and records[i]["state"] in evidence.CONFIRMED
                    and b["verified"].get(i) == receipt(records[i]), "検証記録が一致しません。")
        result[i] = dict(
            id=i,
            answer=a["a"],
            action=a["action"],
            words=a["words"],
            version=b["X"][i]["sha"],
            title=body.get("title"),
            refs=body.get("refs", []),
            impact=body.get("brief"),
            trigger=body.get("when"),
            uncertain=body.get("unsure"),
            decision=body.get("decide"),
            approach=body.get("fix"),
        )
        if records is not None:
            result[i]["verification"] = evidence.show(records[i])
            case = results.regression(records[i])
            if case and a["action"] == ACTIONS["fix"]:
                summary = body.get("brief") or body["title"]
                result[i]["suggested_draft"] = summary + "\n\n" + _regression_request(case, records[i]["plan"])
    return result


def put_draft(run, i, text):
    """No GitHub write API. Bind the wording to the exact finding and user decision."""
    record = selected(run).get(i)
    require(record, "修正依頼・作者への確認・Tipsに選ばれた指摘だけ保存できます。")
    text = text.strip()
    if text and "suggested_draft" in record:
        # Keep the body written for the author. Re-saving the suggested lines
        # or an already completed draft must not append a second request.
        _, _, request = record["suggested_draft"].rpartition("\n\n")
        missing = [line for line in request.splitlines() if line not in text]
        if missing:
            text += "\n\n" + "\n".join(missing)
    require(
        text and len(text) <= 3000 and not SENSITIVE.search(text.encode()),
        "文案が空、長すぎる、または機密値を含んでいます。",
    )
    log(
        run / "drafts.jsonl",
        dict(id=i, answer=record["answer"], version=record["version"], body=text),
    )
    return "コメント案を手元に保存しました。未投稿です。"


def drafts(run):
    choices = selected(run)
    old = {(x["id"], x["answer"], x["version"]): x["body"] for x in lines(run / "drafts.jsonl")}
    paragraphs = ["# コメント案（未投稿）"]
    if not choices:
        paragraphs.append("文案の対象はまだありません。")
    for i, x in choices.items():
        body = old.get((i, x["answer"], x["version"]), "まだ文案を作成していません。")
        refs = "、".join(x["refs"])
        paragraphs.append(f"## {i}　{x['action']}\n\n{refs}\n\n{body}")
        if "verification" in x:
            paragraphs.append("確認範囲　" + x["verification"])
    return "\n\n".join(paragraphs)
