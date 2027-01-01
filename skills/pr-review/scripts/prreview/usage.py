"""Separate provider accounting from CLI traffic. Never launch a model."""

from argparse import ArgumentTypeError
import json
import re
import sys

from . import evidence, intake
from .core import Problem, atomic, json_text, lines, load, require, validated_board

PHASES = {"materials": "資料の確認", "scripts": "台本の作成・修正を含む検証", "other": "その他"}
REPORTS = {**PHASES, "total": "全工程（内訳と別に計測した値）"}
MATERIALS = {"graph", "brief", "focus", "related", "batch", "context", "read", "history", "tests"}


def tokens(value):
    if not re.fullmatch(r"[0-9]{1,16}(/[0-9]{1,16})?", value):
        raise ArgumentTypeError("新規入力/出力 または 合計を、0以上の整数で指定してください。")
    return list(map(int, value.split("/"))) if "/" in value else int(value)


def _value(n):
    """An unknown count stays null. A combined measurement implies no split."""
    if isinstance(n, list):
        require(len(n) == 2 and all(type(x) is int and x >= 0 for x in n),
                "新規入力と出力の記録を確認してください。")
        return dict(input=n[0], output=n[1], total=sum(n))
    require(n is None or type(n) is int and n >= 0, "新規入出力を確認してください。")
    return dict(input=None, output=None, total=n)


def breakdown(state):
    if "measurement" in state:
        values = state["measurement"]["tokens"]
        require("usage" not in state and
                values.get("scripts", {}).get("total") == state["tokens"],
                "自動計測と検証分の記録が一致しません。")
        return {**{k: _value(None) for k in PHASES}, **values}
    values = state.get("usage", {})
    require(isinstance(values, dict) and values.keys() <= REPORTS.keys(),
            "新規入出力の内訳を確認してください。")
    # Older budget records only have the verification total.
    counts = {key: _value(values.get(key, state["tokens"] if key == "scripts" else None))
              for key in PHASES}
    require(counts["scripts"]["total"] == state["tokens"], "検証分の合計と内訳が異なります。")
    # A provider snapshot is authoritative, not an extra phase. Never infer
    # an unreported phase by allocating the remainder of a total.
    counts["all"] = _value(values.get("total"))
    for unit, total in counts["all"].items():
        known = [counts[k][unit] for k in PHASES if counts[k][unit] is not None]
        complete = len(known) == len(PHASES)
        if total is not None:
            require(sum(known) == total if complete else sum(known) <= total,
                    "全体と工程別の使用量が合いません。usage で内訳と --total を同時に更新してください。")
        elif complete:
            counts["all"][unit] = sum(known)
    return counts


def update(state, reported):
    """The usage and budget commands share one cumulative verification counter."""
    require("measurement" not in state, "自動計測済みです。手入力で上書きできません。")
    previous = breakdown(state)
    values = state.setdefault("usage", {})
    for key, raw in reported.items():
        old, new = previous["all" if key == "total" else key], _value(raw)
        require(all(new[k] is None or old[k] is None or new[k] >= old[k] for k in new),
                "新規入出力の累計は減らせません。")
        # A repeated total must not wipe a known input/output pair.
        if key not in values or new["input"] is not None or old["total"] != new["total"]:
            values[key] = raw
        if key == "scripts":
            state["tokens"] = new["total"]
    breakdown(state)  # Check all updated phases together, before persistence.


def register(run, state, reading):
    from .meter import ENVIRONMENT, summarize

    record = summarize(run, reading)
    if "measurement" in state:
        prior = state["measurement"]
        if "condition" not in prior:
            # A repeat import of the identical job can enrich a legacy record.
            old_format = {k: v for k, v in record.items() if k not in (*ENVIRONMENT, "condition")}
            require(prior == old_format, "以前と異なる実行または使用量です。")
            state["measurement"] = record
            return
        require(prior == record,
                "別の実行または異なる使用量が登録済みです。新たな回を指定してください。")
        return
    require("usage" not in state and state["tokens"] is None,
            "手入力の使用量があるため、自動計測の結果を混ぜられません。")
    state["measurement"] = record
    state["since"] = None
    state["tokens"] = record["tokens"].get("scripts", {}).get("total")


def _traffic(run):
    path = run / "usage.json"
    if path.exists():
        require(not path.is_symlink(), "計測記録の場所を確認してください。")
        return load(path)
    return dict(from_start=False, materials=dict(calls=0, chars=0), plans={}, fingerprints={})


def _save(run, change):
    # The caller holds .budget.lock. A failed metric must not cause resubmission
    # of a successful probe, or hide the original validation error.
    try:
        data = _traffic(run)
        change(data)
        atomic(run / "usage.json", data)
    except (Problem, OSError, KeyError, AttributeError, ValueError, TypeError, RecursionError):
        print("入出力量の記録に失敗しました。今回の集計は不完全です。", file=sys.stderr)


def begin(run):
    _save(run, lambda data: data.update(from_start=True))


def material(run, result):
    def change(data):
        data["materials"]["calls"] += 1
        data["materials"]["chars"] += len(result)
    _save(run, change)


def plan(run, command, invoke, *, item=None):
    """Count even invalid submissions, never persist their text or error payload."""
    spec = None
    accepted = False

    def change(data):
        counts = data["plans"].setdefault(command, dict(
            calls=0, rejected=0, unreadable=0, chars=0, revisions=0,
        ))
        counts["calls"] += 1
        if command in ("probe", "ui-preview") and isinstance(spec, dict):
            # Never retain arbitrary request keys, paths or rejected test bodies.
            method = next((key for key in ("blocked", "jest", "ui", "entry", "fact", "build",
                                          "ci", "architecture", "dry") if key in spec), "other")
            totals = counts.setdefault("methods", {}).setdefault(method, dict(calls=0, rejected=0))
            totals["calls"] += 1
            totals["rejected"] += int(not accepted)
        counts["rejected"] += int(not accepted)
        if spec is None:
            counts["unreadable"] += 1
            return
        counts["chars"] += len(json.dumps(spec, ensure_ascii=False, separators=(",", ":")))
        if item and item["kind"] in intake.FINDS:
            key = intake.fingerprint([item.get("id"), item["sha"]])
            current = intake.fingerprint(spec)
            previous = data["fingerprints"].get(key)
            counts["revisions"] += int(previous is not None and current != previous)
            data["fingerprints"][key] = current

    try:
        spec = intake.read_json()
        result = invoke(spec)
        accepted = True
        return result
    finally:
        _save(run, change)


def _verification(run):
    if not evidence.policy(run):
        return None
    b = validated_board(run)
    latest = evidence.history(run, b)
    unknown, pending, stalled = [], [], []
    for key, item in b["X"].items():
        if item["kind"] not in intake.FINDS:
            continue
        row = latest.get(key)
        if evidence.state(row) == evidence.UNKNOWN:
            unknown.append(dict(item=key, reason=row["reason"]))
            if evidence.unfinished(row):
                stalled.append(key)
        elif not row:
            pending.append(key)
    probes = [x for x in lines(run / "verification.jsonl") if x["event"] == "probe"]
    return dict(
        probes=len(probes), accepted_revisions=sum(r["revision"] for r in probes),
        jest_attempts=sum("jest" in r["proof"] for r in probes),
        jest_red=sum(r["proof"].get("jest", {}).get("red") is True for r in probes),
        quickjs_fallbacks=sum("fallback" in r["proof"] for r in probes),
        unconfirmed_count=len(unknown), unconfirmed=unknown, pending_count=len(pending), pending=pending,
        unfinished_count=len(stalled), unfinished=stalled,
    )


def report(run, state):
    data = _traffic(run)
    auto = state.get("measurement")
    return json_text(dict(
        tokens=breakdown(state),
        provider_total=auto is not None or "total" in state.get("usage", {}),
        measurement={k:v for k,v in auto.items() if k not in ("tokens", "job")} if auto else None,
        traffic={k: data[k] for k in ("from_start", "materials", "plans")},
        verification=_verification(run),
    )).rstrip()
