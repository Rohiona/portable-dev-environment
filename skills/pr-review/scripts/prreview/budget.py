"""Per-review verification time. Only CLI boundaries can observe chat-side work."""

import sys
import time

from . import usage
from .core import Problem, atomic, lines, load, lock, require, stamp
from .snapshot import SENSITIVE

PROGRESS_MS = 180_000
INTERVAL_MS = 600_000
VERIFY = {"probe", "ui-preview", "compare-dry"}
READ_ONLY = {"status", "stats", "evidence", "inspect", "selected", "drafts"}
DIALOGUE = {"choose", "next", "more", "intro", "answer", "change", "later", "void"}


def _now():
    # Wall time survives process restarts. Never subtract from an observed total.
    return time.time_ns() // 1_000_000


def _probes(run):
    events = [r for r in lines(run / "verification.jsonl") if r["event"] == "probe"]
    return sum(r["ms"] for r in events), sum(r["revision"] for r in events)


def _read(run):
    path = run / "budget.json"
    if path.exists():
        state = load(path)
        require(
            isinstance(state, dict)
            and state.keys() - {"usage", "measurement"} == {"elapsed", "limit", "since", "tokens", "paused", "legacy", "responses"}
            and all(type(state[k]) is int and state[k] >= 0 for k in ("elapsed", "limit"))
            and state["limit"] >= INTERVAL_MS
            and all(
                state[k] is None or type(state[k]) is int and state[k] >= 0
                for k in ("since", "tokens")
            )
            and type(state["paused"]) is bool
            and (not state["paused"] or state["since"] is None)
            and type(state["legacy"]) is bool
            and isinstance(state["responses"], list),
            "検証時間の記録を確認してください。",
        )
        usage.breakdown(state)
        return state
    # Previous versions recorded only successful calls. Count these once as a lower bound.
    elapsed, _ = _probes(run)
    return dict(
        elapsed=elapsed, limit=INTERVAL_MS, since=None, tokens=None,
        paused=False, responses=[], legacy=bool(elapsed),
    )


def _waiting(state):
    return state["elapsed"] >= state["limit"]


def _observe(state, now):
    if state["since"] is not None:
        state["elapsed"] += max(0, now - state["since"])
        state["since"] = None if _waiting(state) else max(state["since"], now)


def _notice(state, revisions):
    if state["paused"]:
        return "検証を中断しています。本人の再開指示を budget の resume で記録してください。"
    if _waiting(state):
        return (
            "検証を停止しました。進捗と残りの作業を伝え、"
            "続行するか本人に確認してください。回答を budget の continue または pause で記録してください。"
        )
    if state["elapsed"] >= PROGRESS_MS or revisions >= 2 or (state["tokens"] or 0) >= 30_000:
        return "まだ進捗を伝えていない場合は、ここで報告してください。"
    return ""


def _duration(ms):
    seconds = ms // 1000
    return f"{seconds // 60}分{seconds % 60}秒"


def _format(state, ms, revisions):
    tokens = "不明" if state["tokens"] is None else f"{state['tokens']}トークン"
    if state["paused"]:
        phase = "中断中"
    elif _waiting(state):
        phase = "本人の回答待ち"
    else:
        phase = "計測中" if state["since"] is not None else "計測外"
    return (
        f"検証の追加時間（準備・調査を含む） 累計{_duration(state['elapsed'])}、{phase}。"
        + ("以前の準備・調査時間は不明。" if state["legacy"] else "")
        + f"実行検証のみ {round(ms / 1000, 2)}秒、台本修正 {revisions}回。"
        + f"新規入出力（キャッシュ除外） {tokens}。"
        + "3分・新規入出力3万トークン・台本修正2回のいずれかで進捗報告。"
        + f"続行確認は累計{_duration(state['limit'])}時点。"
        + _notice(state, revisions)
    )


def summary(run):
    """Read-only snapshot, also usable inside evidence.record while holding the locks."""
    state = _read(run)
    _observe(state, _now())
    return _format(state, *_probes(run))


def _control(state, args, now):
    action, words = args.operation, args.words
    if args.tokens is not None:
        usage.update(state, {"scripts": args.tokens})
    if action in ("continue", "pause", "resume"):
        require(
            words and words.strip() and not SENSITIVE.search(words.encode()),
            "本人の明示的な発言を記録してください。",
        )
        if action == "pause":
            require(
                not state["paused"] and (state["since"] is not None or _waiting(state)),
                "検証中または回答待ちのときだけ中断できます。",
            )
            state.update(paused=True, since=None)
        else:
            if action == "resume":
                require(state["paused"], "中断中のときだけ再開できます。")
            else:
                require(_waiting(state) and not state["paused"], "続行確認の回答待ちではありません。")
            if _waiting(state):
                state["limit"] = state["elapsed"] + INTERVAL_MS
            state.update(paused=False, since=now)
        state["responses"].append(
            dict(at=stamp(), elapsed=state["elapsed"], action=action, words=words)
        )
    else:
        require(words is None, "この操作には発言を指定できません。")
        if action != "status":
            require(not state["paused"] and not _waiting(state), _notice(state, 0))
            if action == "end":
                state["since"] = None
            elif state["since"] is None:
                state["since"] = now


def guard(run, args, invoke):
    """Hold the outer lock across admission, execution and accounting, including failures."""
    command = args.command
    path = run / "budget.json"
    with lock(run / "review/.budget.lock"):
        # Even at a budget stop, the entire inventory must remain readable.
        # Reading it must not resume, stop or extend the verification clock.
        if command in ("list", "resume", "preview", "libraries"):
            return invoke()
        tracked = path.exists() or (run / "verification.jsonl").exists()
        if not tracked and command not in VERIFY and command not in {"budget", "usage"}:
            return invoke()
        state = _read(run)
        now = _now()
        before = state["elapsed"]
        _observe(state, now)
        if before < state["limit"] and _waiting(state):
            # Freeze the clock even if the next action is rejected.
            atomic(path, state)
        if command == "budget":
            _control(state, args, now)
            atomic(path, state)
            return _format(state, *_probes(run))
        if command == "usage":
            with lock(run / "review/.lock"):
                reported = {k: getattr(args, k) for k in usage.REPORTS if getattr(args, k) is not None}
                if args.collect:
                    usage.register(run, state, args.reading)
                elif reported:
                    usage.update(state, reported)
                report = usage.report(run, state)
                if reported or args.collect:
                    atomic(path, state)
                    if notice := _notice(state, _probes(run)[1]):
                        print(notice, file=sys.stderr)
                return report
        if command not in READ_ONLY and (state["paused"] or _waiting(state)):
            raise Problem(_format(state, *_probes(run)))
        if command in VERIFY and state["since"] is None:
            state["since"] = now
            atomic(path, state)
        active = state["since"] is not None
        prior_revisions = _probes(run)[1] if command == "probe" else None
        warned = active and before < PROGRESS_MS <= state["elapsed"]
        if warned:
            # Preparation alone can cross three minutes before a long tool starts.
            print(_format(state, *_probes(run)), file=sys.stderr, flush=True)
        try:
            output = invoke()
        except KeyboardInterrupt:
            if state["since"] is not None:
                state["paused"] = True
            raise
        else:
            if active and command in DIALOGUE:
                state["since"] = None
            return output
        finally:
            if active:
                _observe(state, _now())
                if state["paused"]:
                    state["since"] = None
                atomic(path, state)
            # Keep the stdout contract of JSON, paginated excerpts and saved question cards.
            # Do not repeat the entire warning after every single file read.
            crossed = active and not warned and before < PROGRESS_MS <= state["elapsed"]
            revised = prior_revisions is not None and prior_revisions < 2 <= _probes(run)[1]
            if _waiting(state) or state["paused"] or crossed or revised:
                ms, revisions = _probes(run)
                if _notice(state, revisions):
                    print(_format(state, ms, revisions), file=sys.stderr)
