"""Accept reviewed evidence locally. Store each validated entry before acknowledging progress."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import json
import re
import tempfile
import sys
from . import axes, nine
from .core import (
    ENGINE,
    Problem,
    atomic,
    digest,
    json_text,
    lines,
    load,
    log,
    node_env,
    parse_key_list,
    require,
    run_child,
    validated_board,
)
from .snapshot import SENSITIVE, allowed

FINDING_FIELDS = set(
    """key kind title brief when fix touch size tests decide risk scope
weight harm place premise happens undecided now trouble recover before_answer
before_why before_refs purpose refs unsure replace""".split()
)
FINDS = {"指摘", "抜け"}
NO_DECISION = {
    "",
    "なし",
    "無し",
    "特になし",
    "該当なし",
    "見つからない",
    "不要",
    "未定",
    "未決",
    "未確認",
    "不明",
    "分からない",
    "n/a",
    "tbd",
    "-",
    "ー",
}
WHAT = {"反例あり", "反例なし", "未確認"}
ID = re.compile(r"[A-Za-z0-9_-]{1,52}")
REF = re.compile(r"(?:(repo|before)/)?(.+):([1-9]\d*)(?:-([1-9]\d*))?")

ALLOWED_KEYS = {"about", "checked", "findings", "checks", "omitted", "axes", "comparisons",
                "reviews", "consultations"}
EMPTY_REASON = NO_DECISION | {"対象外", "問題なし", "理由なし", "見送り", "論点"}
SAME = ("結果が同じ", "目的が違う")
OCCURS = ("ある", "ない", "不明")
SHORTS = {"title": 70, "brief": 60, "when": 60, "fix": 60, "decide": 60, "risk": 60, "unsure": 60}
RETRY_WORK = "この提出の checked は未登録です。正しい omitted は保存しました。不備と checked を再提出してください。"
RETRY_REVIEWS = "この提出の reviews と consultations は未登録です。正しい omitted は保存しました。不備を直して再提出してください。"
RETRY_STEP = "この項目は未完了です。不備を直し、同じ turn でこの項目を再提出してください。"


def ref(run, value, side, *, doc=False):
    require(isinstance(value, str), "根拠はファイル名と行番号で記入してください。")
    m = REF.fullmatch(value)
    require(m and m[2] == m[2].strip() and allowed(m[2]), "参照の形式または対象が無効です。")
    path = m[2]
    if doc and path == "desc.md" and not m[1]:
        p = run / "input" / "desc.md"
    else:
        require(not m[1] or m[1] == side, "参照の版が違います。")
        base = (run / "input" / side).resolve()
        p = base / path
        require(p.resolve().is_relative_to(base), "範囲外の参照です。")
    require(p.is_file(), f"該当するファイルがありません。{value}")
    a, b = int(m[3]), int(m[4] or m[3])
    require(1 <= a <= b <= len(p.read_text().splitlines()), f"範囲が無効です。{value}")


def validate_finding(run, f):
    require(
        isinstance(f, dict) and not set(f) - FINDING_FIELDS,
        "指摘に未知の項目があります。format を確認してください。",
    )
    require(
        ID.fullmatch(str(f.get("key", ""))),
        "key は英数字、ハイフン、アンダースコアを使ってください。",
    )
    f["key"] = str(f["key"])
    for k, v in f.items():
        if k == "replace":
            require(type(v) is bool, "replace は真偽値で指定してください。")
        elif k in ("touch", "refs", "before_refs"):
            require(isinstance(v, list), "参照は配列で指定してください。")
            for r in v:
                ref(run, r, "before" if k == "before_refs" else "repo", doc=k != "before_refs")
        else:
            require(isinstance(v, str) and v.strip(), f"{k} が空か文字列ではありません。")
            require(
                all(ch.isprintable() or ch in "　" for ch in v),
                f"{k} の中の改行・制御文字を取り除いてください。",
            )
            require(
                len(v) <= SHORTS.get(k, 800), f"{k} は {SHORTS.get(k, 800)} 字以内にしてください。"
            )
    require(f.get("kind") in FINDS, "kind は指摘または抜けです。")
    require(f.get("refs"), "変更後の根拠を1つ以上書いてください。")
    if f.get("before_answer") in ("はい", "いいえ"):
        require(
            f.get("before_refs"),
            "変更前の根拠が必要です。新規コードで比較不能なら不明を使ってください。",
        )
    if f.get("place") not in (None, "分からない", "desc.md"):
        require(
            allowed(f["place"]) and (run / "input/repo" / f["place"]).is_file(),
            "中心ファイルのパスが無効です。",
        )
    if f.get("fix") == "なし":
        require(not f.get("touch"), "修正案なしのとき touch は空の配列にします。")
    else:
        require(f.get("touch"), "修正案で変更する箇所を1つ以上書いてください。")
    for k in (
        "title",
        "brief",
        "when",
        "before_why",
        "before_answer",
        "scope",
        "fix",
        "size",
        "tests",
        "decide",
        "risk",
        "unsure",
    ):
        require(f.get(k), f"{k} を指定してください。")
    if f["kind"] == "指摘":
        require(
            all(f.get(k) for k in ("purpose", "happens", "recover", "weight")),
            "指摘の根拠・手順・回避策・重さが必要です。",
        )
    else:
        require(
            f["decide"].strip().rstrip("。．.").strip().casefold() not in NO_DECISION,
            "抜けの decide には、人が決める仕様を短く書いてください。",
        )
        require(f.get("now") and f.get("undecided"), "抜けには今の動きと未決事項が必要です。")
    require(f.get("premise") and f.get("trouble"), "前提と具体的な実害が必要です。")
    return f


def tool(run, args, path=None):
    path = path or run / "review" / "chat"
    n = load(run / "source.json")["nchecks"]
    env = node_env(
        DIR=str(path),
        WHO="chat",
        ROOT=str(run / "input"),
        QS=str(n),
        PLANS=str(path),
        ABOUT="1",
        PR_REVIEW_STRICT="1",
    )
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "submit", "arguments": args},
    }
    data = (json.dumps(request, ensure_ascii=False, allow_nan=False) + "\n").encode()
    raw = run_child(["node", str(ENGINE / "store/submit.cjs")], data=data, env=env, cwd=ENGINE)
    answer = json.loads(raw)
    require("result" in answer, "記録用の道具に再提出してください。")
    text = answer["result"]["content"][0]["text"]
    require(
        not text.startswith("道具の失敗"),
        "記録時に問題がありました。status で確認して同じ内容を再提出してください。",
    )
    return text


def traced(run, question, check):
    """A question that compares places is denied place by place, never by saying
    the value does not come up. Fold the answer into the note the person reads."""
    places = {t["ref"]: t for t in question["trace"]}
    names = "、".join(places)
    denied = check["result"] == "反例なし"
    given = check.get("outcomes")
    if not denied:
        require("reason" not in check, "reason は反例なしのときだけ書きます。")
        if given is None and "occurs" not in check:
            return check
    require(
        (given is None and not denied)
        or (isinstance(given, list) and given and all(isinstance(x, dict) for x in given)),
        "この問いの反例なしには、outcomes に利用先ごとの結果と根拠の行が必要です。利用先は "
        + names
        + "。その値が返る入力が入ってこないことは、反例なしの理由になりません。"
        "結果が違い、目的の違いで説明できなければ反例あり、追い切れなければ未確認にします。",
    )
    seen = {}
    for x in given or []:
        require(
            set(x) == {"site", "result", "refs"} and x["site"] in places and x["site"] not in seen,
            "outcomes の各件は site、result、refs を指定し、site には問いの利用先を1回ずつ書きます。利用先は "
            + names,
        )
        text = x["result"]
        require(
            isinstance(text, str)
            and text.isprintable()
            and len(text) <= 160
            and text.strip().rstrip("。．.").strip().casefold() not in NO_DECISION,
            "outcomes の result に、その値が返ったあと最後に何が起きるかを160字以内で書いてください。",
        )
        proof = x["refs"]
        require(
            isinstance(proof, list) and proof and all(isinstance(r, str) for r in proof),
            "outcomes の refs に根拠の行が必要です。",
        )
        for r in proof:
            ref(run, r, "repo")
        scope = places[x["site"]]["scope"]
        file, first, last = REF.fullmatch(scope).group(2, 3, 4)
        require(
            any(
                m[2] == file and int(m[3]) <= int(last) and int(m[4] or m[3]) >= int(first)
                for m in map(REF.fullmatch, proof)
            ),
            f"{x['site']} の根拠に、その利用先の範囲 {scope} の行がありません。",
        )
        seen[x["site"]] = f"{x['site']}＝{text.strip()}（{'、'.join(proof)}）"
    if denied:
        missing = [k for k in places if k not in seen]
        require(not missing, "outcomes に次の利用先がありません。" + "、".join(missing))
        require(
            check.get("reason") in SAME,
            "reason は「結果が同じ」「目的が違う」のどちらかです。"
            "結果が違い、目的の違いで説明できなければ反例ありにします。",
        )
    require(
        check.get("occurs") in OCCURS,
        "occurs に、その値が返る入力が今の作りで入ってくるかを「ある」「ない」「不明」で書いてください。",
    )
    head = (check["reason"] + "。" if denied else "") + "その値が返る入力は「" + check["occurs"] + "」"
    rest = {k: v for k, v in check.items() if k not in ("outcomes", "reason", "occurs")}
    note = str(rest.get("note", "")).strip()
    return {**rest, "note": "　".join(x for x in (note, f"［{head}］", "／".join(seen.values())) if x)}


def validate_omissions(run, items):
    """Require a reason even for preferences. Older stored titles remain readable."""
    for item in items:
        require(
            isinstance(item, dict) and set(item) == {"title", "note", "refs"},
            "omitted の各件には title、note、refs が必要です。根拠の行がない場合は refs に [] を指定してください。",
        )
        title = item["title"]
        require(
            isinstance(title, str) and title.strip() and title.isprintable() and len(title) <= 120,
            "omitted の題は空欄にせず120字以内で書いてください。",
        )
        note = item["note"]
        require(
            isinstance(note, str)
            and note.isprintable()
            and len(note) <= 300
            and note.strip().rstrip("。．.").strip().casefold() not in NO_DECISION,
            "omitted の note に候補にしなかった理由を300字以内で書いてください。",
        )
        refs = item["refs"]
        require(
            isinstance(refs, list) and all(isinstance(x, str) for x in refs),
            "omitted の refs は根拠の行を並べた配列です。根拠の行がない場合は [] を指定してください。",
        )
        for r in refs:
            ref(run, r, "before" if r.startswith("before/") else "repo", doc=True)


def review_notes(questions, checks, omitted, restored):
    """Preserve the original IDs. Linked questions follow the existing finding."""
    result = {}
    for i, q in enumerate(questions, 1):
        key = f"問い{i}"
        e = checks.get(key)
        if not e or e.get("flaws") or key in restored:
            continue
        if e["result"] not in ("未確認", "反例なし") or e["findings"]:
            continue
        result[key] = dict(
            title=q["title"], note=e.get("note", ""), fact=q.get("fact", ""), status=e["result"]
        )
    for i, o in enumerate(omitted, 1):
        key = f"T{i}"
        if key not in restored and isinstance(o, dict):
            result[key] = dict(
                title=o["title"], note=o["note"], fact="、".join(o["refs"]), status="補足"
            )
    return result


def registered(events):
    """One canonical body per ID. Exact duplicate submissions retain their check keys."""
    by_id = {e["id"]: e for e in events if e["t"] == "finding"}
    result = {}
    for e in events:
        if e["t"] in ("finding", "alias"):
            require(e["id"] in by_id, "参照先の指摘がありません。")
            result[e["key"]] = by_id[e["id"]]
    return result


def _unresolved(attempts):
    """An unrelated successful submission cannot clear a rejected key or question."""
    pending = {}
    for row in attempts:
        for key in row.get("accepted", []):
            pending.pop(key, None)
        pending.update(row.get("rejected", {}))
    last = attempts[-1]["errors"] if attempts else []
    return [*last, *(message for message in pending.values() if message not in last)]


def _rejected_findings(events):
    pending = {}
    for e in events:
        if e["t"] in ("finding", "alias"):
            pending.pop(e["key"], None)
        if e["t"] == "rejected":
            pending[e["key"]] = "、".join(e["why"])
    return [f"{key}（{why}）" for key, why in pending.items()]


def _review_plan(run):
    plan = load(run / "input/plan.json")
    if "extraction" in plan and "graph" in plan:
        from .graph import check_plan
        check_plan(run, plan)
    return plan


def current(run):
    """Status always comes from the accepted records, not the worker's final sentence."""
    plan = _review_plan(run)
    if load(run / "source.json").get("demo"):
        return dict(
            ready=True,
            remaining=[],
            questions=[],
            groups=[],
            comparisons=[],
            pending=[],
            omitted=[],
            restored=[],
            notes={},
            finding_keys=[],
            about=True,
        )
    events = lines(run / "review/chat/out.jsonl")
    checks = {}
    findings = registered(events)
    about = False
    for e in events:
        kind = e["t"]
        if kind == "check":
            checks[e["id"]] = e
        if kind == "about" and not e.get("flaws"):
            about = True
    work = lines(run / "work.jsonl")
    recorded, reviewed, advice, _ = axes.collect(plan, work, findings, EMPTY_REASON)
    omitted = [item for row in work for item in row.get("omitted", [])]
    extra = {}
    if "extraction" in plan:
        from . import sequence

        left, remaining_pairs, remaining_groups = [], [], []
        extra = dict(reviews=[card["id"] for card in plan["extraction"]["cards"]
                              if card["id"] not in reviewed],
                     review_counts=dict(Counter(cell["result"] for cell in reviewed.values())),
                     consultations=len(advice))
        if sequence.ordered(plan):
            extra["stepPending"] = sequence.pending(plan, work, run=run)
            if "evidenceVersion" in plan:
                from . import evidence_steps
                extra["evidenceProgress"] = evidence_steps.report(plan, work)["evidenceProgress"]
    else:
        impact = plan.get("impact", {})
        remaining_pairs = [p["id"] for p in impact.get("jsx", {}).get("comparisons", [])
                           if p["id"] not in reviewed]
        remaining_groups = [g["id"] for g in impact.get("groups", []) if g["id"] not in recorded]
        checked = {key for row in work for key in row["checked"]}
        left = [p["id"] for p in plan["packets"] if p["id"] not in checked]
    qs = []
    for i in range(1, len(plan["questions"]) + 1):
        key = "問い" + str(i)
        e = checks.get(key)
        if (
            not e
            or e.get("flaws")
            or (
                e["result"] == "反例あり"
                and (not e.get("findings") or any(k not in findings for k in e["findings"]))
            )
        ):
            qs.append(key)
    if nine.enabled(plan):
        extra["viewProgress"] = nine.progress(plan, work, EMPTY_REASON, checks)
        for item in extra["viewProgress"]["missing"]:
            if item.startswith("問い") and item not in qs:
                qs.append(item)
    problems = ["不備 " + k for k, v in findings.items() if v.get("flaws")]
    problems.extend(_rejected_findings(events))
    problems.extend(_unresolved(lines(run / "attempts.jsonl")))
    reopened = {e["restored"] for e in events if e.get("restored")}
    return dict(
        ready=bool(about and not (left or qs or remaining_groups or remaining_pairs
                                  or extra.get("reviews") or extra.get("stepPending")
                                  or extra.get("viewProgress", {}).get("missing") or problems)),
        groups=remaining_groups,
        comparisons=remaining_pairs,
        remaining=left,
        questions=qs,
        pending=problems,
        omitted=omitted,
        restored=sorted(reopened),
        notes=review_notes(plan["questions"], checks, omitted, reopened),
        finding_keys=list(findings),
        about=about,
        **extra,
    )


def read_json():
    def no_duplicates(pairs):
        o = {}
        for k, v in pairs:
            require(k not in o, "同じキーが重複しています。")
            o[k] = v
        return o

    data = sys.stdin.buffer.read(1_000_001)
    require(
        0 < len(data) <= 1_000_000 and not SENSITIVE.search(data),
        "JSONが空、過大、または機密値の可能性があります。",
    )
    try:
        obj = json.loads(data, object_pairs_hook=no_duplicates)
    except ValueError as e:
        raise Problem("JSONを読み取れません。引用符、改行、末尾のカンマを確認してください。") from e
    require(isinstance(obj, dict), "最上位にはJSONオブジェクトが必要です。")
    return obj


def fingerprint(payload):
    return digest(json.dumps(payload, sort_keys=True, allow_nan=False).encode())


def _receipt(run):
    """Bind the entire submission history, including zero counts and superseded rows."""
    from . import sequence

    def checksum(name):
        path = run / name
        require(path.is_file() and not path.is_symlink(), f"提出記録の照合に必要な {name} がありません。")
        return digest(path.read_bytes())

    names = ("input/plan.json", "review/chat/out.jsonl", "work.jsonl", "attempts.jsonl")
    result = {name: checksum(name) for name in names}
    if sequence.ordered(load(run / "input/plan.json")):
        result["review/sequence.json"] = checksum("review/sequence.json")
    return result


def legacy_format(info):
    """A review started before 1.15 may already contain title-only omissions."""
    version = info.get("tool_version")
    if version is None:
        return True
    match = re.match(r"^(\d+)\.(\d+)(?:\.|$)", str(version))
    return bool(match and tuple(map(int, match.groups())) < (1, 15))


def verify_receipt(run):
    """Return False only for demos and pre-receipt runs. Missing data is never an empty review."""
    try:
        info = load(run / "source.json")
        require(isinstance(info, dict), "対象の記録 source.json の形式が不正です。")
        if info.get("demo"):
            return False
        path = run / "done.json"
        require(path.is_file() and not path.is_symlink(), "確定記録 done.json がありません。")
        done = load(path)
        require(isinstance(done, dict), "確定記録 done.json の形式が不正です。")
        if "receipt" not in done:
            require(legacy_format(info), "確定記録 done.json に提出内容の照合情報がありません。")
            return False
        require(done["receipt"] == _receipt(run),
                "提出記録が確定時または訂正時の内容と一致しません。元の記録を確認してください。")
        return True
    except (OSError, ValueError) as exc:
        raise Problem("確定記録または提出記録を読み取れません。元の記録を確認してください。") from exc


def submit(run, payload, *, part=None):
    from . import sequence

    require(
        not (run / "done.json").exists(),
        "すでに受付を終了しました。根拠の訂正には amend を使ってください。",
    )
    plan = _review_plan(run)
    extracted = "extraction" in plan
    ordered = sequence.ordered(plan)
    receipt = {}
    if ordered:
        step = sequence.authorize(run, plan, payload, part)
        if step is None:
            return "同じ内容で受理済みです。", []
        payload_id = step["payload"]
        receipt["step"] = step
        if step["id"].startswith("K"):
            log(run / "work.jsonl", dict(payload=payload_id,checked=[],omitted=[],
                                        evidence=payload["evidence"],step=step))
            return f"{step['id']} の根拠を受理しました。", []
        # Preserve the caller's original turn and key types for retry matching.
        payload = deepcopy(payload)
        payload.pop("turn")
    require(
        set(payload) <= (ALLOWED_KEYS | {"views"} if nine.enabled(plan) else ALLOWED_KEYS) and payload, "未対応の入力です。format で確認してください。"
    )
    if part is not None and not ordered:
        from .focus import validate_part
        require(not {"axes", "comparisons", "consultations"} & set(payload),
                "設計相談は取りまとめ役が提出してください。" if extracted else
                "組をまたぐ影響の評価は取りまとめ役が提出してください。")

        payload = deepcopy(payload)
        validate_part(run, part, payload)
        receipt = {"part": part, "receipt": fingerprint(payload)}
        for row in lines(run / "work.jsonl"):
            if part in (row.get("reviews", {}) if extracted else row["checked"]):
                require(row.get("receipt") == receipt["receipt"],
                        ("このカード" if extracted else "この束") + "は受理済みです。訂正は取りまとめ役が行います。")
                return f"{part} は同じ内容で受理済みです。", []
    checked = parse_key_list(payload.get("checked", []))
    if not extracted:
        require(set(checked) <= {x["id"] for x in plan["packets"]}, "指定の差分の束がありません。")
    for k in ("findings", "checks", "omitted"):
        require(isinstance(payload.get(k, []), list), f"{k} は配列です。")
    args = {}
    if "about" in payload:
        a = payload["about"]
        require(
            isinstance(a, dict)
            and isinstance(a.get("change"), str)
            and 0 < len(a["change"].strip()) <= 80
            and isinstance(a.get("know"), list)
            and len(a["know"]) <= 3
            and all(isinstance(x, str) and 0 < len(x) <= 60 for x in a["know"]),
            "about.change は80字まで、know は各60字、3件までです。",
        )
        args["about"] = a
    # Reject a bad item independently: do not discard other, valid items in its batch.
    invalid, rejected, omitted, accepted_titles = [], {}, [], set()
    for index, item in enumerate(payload.get("omitted", []), 1):
        try:
            validate_omissions(run, [item])
            omitted.append(item)
            accepted_titles.add("omitted:" + item["title"])
        except Problem as e:
            label = f"候補外 {index} 件目"
            title = item.get("title") if isinstance(item, dict) else item
            if isinstance(title, str) and title.strip() and title.isprintable() and len(title) <= 120:
                label += f"（{title}）を同じ題で訂正してください。"
                rejected["omitted:" + title] = f"{label}　{e}"
            invalid.append(f"{label}　{e}")
    good = []
    used = set()
    recorded = lines(run / "review/chat/out.jsonl")
    previous = registered(recorded)
    for index, item in enumerate(payload.get("findings", []), 1):
        try:
            f = validate_finding(run, item)
            key = f["key"]
            require(key not in used, "同じ提出で key が重複しています。")
            if key in previous and f.get("replace"):
                original = previous[key]["key"]
                require(key == original, f"重複した別名では訂正できません。元の key {original} を使ってください。")
            used.add(key)
            good.append(f)
        except Problem as e:
            key = str(item.get("key", "")) if isinstance(item, dict) else ""
            label = f"指摘 {index} 件目"
            if ID.fullmatch(key):
                label += f"（{key}）"
                retry = previous[key]["key"] if key in previous and item.get("replace") else key
                rejected[retry] = f"{label}　{e}"
            invalid.append(f"{label}　{e}")
    if good:
        args["findings"] = good
    checks, answered = [], set()
    questions = {f"問い{i}" for i in range(1, len(plan["questions"]) + 1)}
    for index, check in enumerate(payload.get("checks", []), 1):
        key = check.get("id") if isinstance(check, dict) else None
        try:
            require(isinstance(key, str) and key in questions, "問い番号が無効です。")
            require(key not in answered, "同じ提出で問い番号が重複しています。")
            require(isinstance(check.get("result"), str) and check["result"] in WHAT,
                    "不明なら未確認にします。")
            keys = parse_key_list(check.get("findings", []))
            require(set(keys) <= used | set(previous), "関連する指摘の key がありません。")
            require(
                check["result"] != "反例なし" or not keys,
                "反例なしには指摘をひも付けず、理由と根拠を書いてください。",
            )
            if check["result"] == "反例あり":
                require(
                    keys and set(keys) <= used | set(previous),
                    "先に関連する指摘を正しく提出してください。",
                )
            else:
                require(
                    isinstance(check.get("note"), str)
                    and check["note"].strip().rstrip("。．.").strip().casefold() not in NO_DECISION,
                    "未確認点または否定できる根拠を記載してください。",
                )
            question = plan["questions"][int(check["id"][2:]) - 1]
            if question.get("trace"):
                check = traced(run, question, check)
            else:
                require(
                    not ({"outcomes", "reason", "occurs"} & set(check)),
                    "outcomes・reason・occurs は、利用先ごとの行き先が付いた問いだけで使います。",
                )
            if check["result"] == "反例なし" or check.get("refs"):
                proof = check.get("refs", [])
                require(
                    isinstance(proof, list) and all(isinstance(x, str) for x in proof),
                    "反例なしの refs は配列で指定してください。",
                )
                for r in proof:
                    ref(run, r, "before" if r.startswith("before/") else "repo", doc=True)
                if not proof:
                    refs = re.findall(
                        r"(?:repo/|before/)[^ `、。\n:]+:[0-9]+(?:-[0-9]+)?", check["note"]
                    )
                    require(
                        refs,
                        "反例なしには根拠の行が必要です。確認できなければ未確認を使ってください。",
                    )
                    for r in refs:
                        ref(run, r, "before" if r.startswith("before/") else "repo")
                else:
                    check = {**check, "note": str(check.get("note", "")) + "　" + "、".join(proof)}
            checks.append(check)
            answered.add(key)
        except Problem as e:
            label = f"確認 {index} 件目"
            if isinstance(key, str) and key in questions:
                label += f"（{key}）"
                rejected[key] = f"{label}　{e}"
            invalid.append(f"{label}　{e}")
    if checks:
        args["checks"] = checks
    prior_rows = lines(run / "work.jsonl")
    extra_refs = set()

    def verify_line(location):
        if location not in extra_refs:
            ref(run, location, "before" if location.startswith("before/") else "repo")
            extra_refs.add(location)

    _, _, _, evaluations = axes.collect(plan, prior_rows, set(previous) | used,
                                        EMPTY_REASON, submission=payload, check_line=verify_line)
    if nine.enabled(plan):
        evaluations.update(nine.submission(plan, prior_rows, payload, EMPTY_REASON, verify_line))
    message = tool(run, args) if args else ""
    written = lines(run / "review/chat/out.jsonl")[len(recorded):] if args else []
    refused = [e for e in written if e["t"] in ("rejected", "check-rejected", "about-rejected")]
    accepted = (used | answered | accepted_titles) - {e.get("key", e.get("id")) for e in refused}
    if ordered:
        # A later turn cannot resubmit this turn's answers. Resolve all earlier
        # refusals before committing its step, including collector-level errors.
        invalid.extend(f"{e.get('key', e.get('id', 'about'))}（{'、'.join(e['why'])}）" for e in refused)
        if not invalid:
            attempts = lines(run / "attempts.jsonl")
            invalid.extend(_unresolved([*attempts, dict(accepted=accepted, errors=[])]))
            invalid.extend(_rejected_findings([*recorded, *written]))
        if invalid:
            invalid.append(RETRY_STEP)
        message = "" if invalid else "この項目を受理しました。"
    else:
        payload_id = digest(json_text(payload).encode())
        if invalid or refused:
            invalid.append(RETRY_REVIEWS if extracted else RETRY_WORK)
    # A partial submission can add notes, but cannot certify a packet. Retrying a
    # subset retains every T number, including same-titled notes with distinct evidence.
    seen = {fingerprint(o) for row in prior_rows for o in row.get("omitted", [])}
    additions = []
    for item in omitted:
        signature = fingerprint(item)
        if signature not in seen:
            additions.append(item)
            seen.add(signature)
    attempt = dict(payload=payload_id, errors=invalid, rejected=rejected, accepted=sorted(accepted))
    # The step is the commit point. A crash before this append leaves the same
    # item available for retry, even after the collector accepted a check.
    if ordered:
        log(run / "attempts.jsonl", attempt)
    if invalid:
        if additions:
            log(run / "work.jsonl", dict(payload=payload_id, checked=[], omitted=additions, partial=True))
    elif ordered or not any(x["payload"] == payload_id and not x.get("partial") for x in prior_rows):
        log(run / "work.jsonl", dict(payload=payload_id, checked=checked, omitted=additions, **evaluations, **receipt))
    if not ordered:
        log(run / "attempts.jsonl", attempt)
    if part and not invalid:
        # The shared collector lists the entire run's open checks; do not
        # prompt an investigator to submit someone else's unfinished work.
        message = f"{part} の提出を受理しました。全体の確認と確定は取りまとめ役が行います。"
    return message, invalid


def submit_and_finish(run, payload):
    """Called under the run lock. Only the final batch may replay a successful close."""
    submission = fingerprint(payload)
    done = run / "done.json"
    if done.exists():
        verify_receipt(run)
        require(
            load(done).get("submission") == submission,
            "確定済みのため提出できません。根拠の訂正には amend を使ってください。",
        )
        return "同じ内容で確定済みです。"

    # submit normalizes finding keys in place; a retry must compare the original JSON.
    _, errors = submit(run, deepcopy(payload))
    c = current(run)
    if errors or not c["ready"]:
        raise Problem(_unfinished(run, c))
    _save_done(run, submission)
    return "提出内容を確定しました。"


def _unfinished(run, c):
    detail = ["未確定です。受理した内容は保存しました。"]
    ordered = "stepPending" in c
    if c.get("viewProgress", {}).get("missing"):
        progress = c["viewProgress"]
        detail.append(f"{progress['axisCount']}観点の未提出　" + "、".join(progress["missing"]))
    if c.get("stepPending"):
        detail.append("次の項目　" + c["stepPending"])
    if not ordered and not c["about"]:
        detail.append("未提出　about（変更の概要と前提）")
    for key, label in (("remaining", "未確認の差分"), ("reviews", "未判定のカード"), ("questions", "未回答の問い"),
                       ("groups", "8観点が未提出の組"), ("comparisons", "未判定の比較")):
        ids = c.get(key)
        if not ordered and ids:
            more = f" ほか{len(ids) - 8}件" if len(ids) > 8 else ""
            detail.append(label + "　" + "、".join(ids[:8]) + more)
    # Keep the retry notice visible even for a large batch.
    retry = RETRY_STEP if ordered else RETRY_REVIEWS if "reviews" in c else RETRY_WORK
    problems = [reason for reason in c["pending"] if reason != retry]
    for reason in problems[:3]:
        detail.append("入力不備　" + (reason[:160] + "…" if len(reason) > 160 else reason))
    if len(problems) > 3:
        detail.append(f"入力不備はほかに{len(problems) - 3}件あります。")
    if retry in c["pending"]:
        detail.append(retry)
    detail.append(f"詳細は status {run.name} で確認できます。")
    if ordered:
        detail.append(f"pr-review brief {run.name} で現在の項目を確認してください。")
    else:
        detail.append(f"不足分を submit {run.name} --finish で再提出してください。")
    return "\n".join(detail)


def finish(run):
    if (run / "done.json").exists():
        verify_receipt(run)
        return
    require(current(run)["ready"], "確認が残っています。status で未確認分を確認してください。")
    _save_done(run)


def _save_done(run, submission=None):
    b = validated_board(run)
    require(
        not b["stop"] and not any(x.get("flaws") for x in b["X"].values()),
        "不備が残っています。status と提出内容を確認してください。",
    )
    # The successful submission separates reading from verification in a trial.
    record = {"time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
              "n": b["n"], "receipt": _receipt(run), "verification_ids": []}
    if submission is not None:
        record["submission"] = submission
    atomic(run / "done.json", record)


def amend(run, item, reason, payload):
    """Append an evidence correction, never a decision. Only this ID loses its old binding."""
    require((run / "done.json").exists(), "確定前の修正は submit の replace で行います。")
    require(not load(run / "source.json").get("demo"), "練習用の原文は変更できません。")
    sealed = verify_receipt(run)
    require(
        reason.strip() and len(reason) <= 300 and not SENSITIVE.search(reason.encode()),
        "新たに確認した事実を300字以内で指定してください。",
    )
    state = validated_board(run)
    records = lines(run / "review/chat/out.jsonl")
    active = {e["id"]: e for e in records if e["t"] == "finding"}
    restore = item.startswith(("T", "問い"))
    require(
        payload
        and not (set(payload) & {"replace", "key", "id", "action", "sha", "shown", "restored"}),
        "修正するフィールドだけを提出してください。",
    )
    if restore:
        c = current(run)
        require(
            (item in c["notes"] or item in [f"T{i + 1}" for i in range(len(c["omitted"]))])
            and item not in c["restored"],
            "指定の題は未登録、またはすでに候補へ戻っています。",
        )
        key = "restored-" + item.replace("問い", "question-")
        known = registered(records)
        while key in known:
            key += "x"
        i = "chat-" + str(max([int(k.split("-")[-1]) for k in active] + [0]) + 1)
        b = {**payload, "key": key}
    else:
        require(item in active and item in state["X"], "修正する指摘のIDが見つかりません。")
        i = item
        old = active[item]
        b = {k: v for k, v in old["body"].items() if v != ""}
        b.update(payload)
        b["key"] = old["key"]
        require(
            any(
                k not in {"weight", "title", "harm", "place"} and old["body"].get(k) != v
                for k, v in payload.items()
            ),
            "表記や重さだけの修正で人の判断は解除しません。",
        )
    validate_finding(run, b)
    with tempfile.TemporaryDirectory(prefix="pr-amend-") as test:
        answer = tool(run, {"findings": [b]}, Path(test))
        valid = [
            e for e in lines(Path(test) / "out.jsonl") if e["t"] == "finding" and not e.get("flaws")
        ]
        require(len(valid) == 1, "訂正を保存しませんでした。" + answer)
        event = valid[0]
    event.update(id=i, reason=reason, amend=True)
    if restore:
        event["restored"] = item
    else:
        # Even a later return to the original text is a new revision, not a renewed approval.
        event["previous"] = old["sha"]
        event["sha"] = digest((old["sha"] + ":" + event["sha"] + ":" + event["time"]).encode())[:24]
    log(run / "review/chat/out.jsonl", event)
    if sealed:
        # The run lock covers the append and the atomic update. A crash between
        # them leaves a detectable mismatch, never a silently shortened history.
        done = load(run / "done.json")
        name = "review/chat/out.jsonl"
        done["receipt"][name] = digest((run / name).read_bytes())
        atomic(run / "done.json", done)
    return f"{i} を保存しました。一覧は list {run.name} で確認できます。"
