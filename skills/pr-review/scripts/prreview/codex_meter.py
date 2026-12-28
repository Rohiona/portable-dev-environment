"""One completed Codex rollout or exec --json job. Ignore all message content."""

from collections import Counter

from .core import require
from .meter_common import Environment, count, timestamp

INVALID = "Codex の記録が不完全か、複数の実行が混在しています。1回の完了記録を指定してください。"
COUNTERS = "Codex の使用量とキャッシュの記録が整合しません。"


def _id(value):
    require(isinstance(value, str) and value.strip() and len(value) <= 512, INVALID)
    return value


def _time(event):
    raw = event.get("timestamp")
    ms = timestamp(raw)
    require(raw is None or (ms is not None and ms >= 0), INVALID)
    return ms


def _tokens(data):
    require(isinstance(data, dict), COUNTERS)
    prompt = count(data.get("input_tokens"))
    cached = count(data.get("cached_input_tokens"))
    output = count(data.get("output_tokens"))
    require(cached <= prompt, COUNTERS)
    if "total_tokens" in data:
        require(count(data["total_tokens"]) == prompt + output, COUNTERS)
    # Reasoning is part of output_tokens. Cache creation belongs to new input.
    written = None
    if "cache_write_input_tokens" in data:
        written = count(data["cache_write_input_tokens"])
        require(written <= prompt - cached, COUNTERS)
    thinking = None
    if "reasoning_output_tokens" in data:
        thinking = count(data["reasoning_output_tokens"])
        require(thinking <= output, COUNTERS)
    return prompt - cached, output, cached, written, thinking


def _result(session, values, start, end, samples, env):
    duration = None
    if start is not None and end is not None:
        require(end >= start, INVALID)
        duration = end - start
    fresh, output, cached, written, thinking = values
    return dict(**env.report(thinking), session=session, input=fresh, output=output, cached=cached, cache_write=written,
                duration_ms=duration, cost_usd=None, samples=samples, bounds=(start, end))


def _exec(header, stream):
    """A single turn.completed reports a total, not a per-step timeline."""
    session = _id(header.get("thread_id"))
    env = Environment()
    env.configure(version=header.get("cli_version"), model=header.get("model"),
                  effort=header.get("effort"))
    start = _time(header)
    started = False
    usage = None
    for row in stream:
        require(isinstance(row, dict) and usage is None, INVALID)
        kind = row.get("type")
        if kind == "turn.started":
            require(not started, INVALID)
            env.configure(version=row.get("cli_version"), model=row.get("model"),
                          effort=row.get("effort"))
            started = True
        elif kind == "turn.completed":
            require(started, INVALID)
            usage = _tokens(row.get("usage"))
            env.observe(row.get("model"))
            env.observe(row["usage"].get("model"))
            end = _time(row)
        else:
            require(started and kind in ("item.started", "item.updated", "item.completed"), INVALID)
    require(usage is not None, INVALID)
    return _result(session, usage, start, end, [], env)


def _window(pair, lower, upper):
    """Use only an unambiguous request and response within a single counter interval."""
    if len(pair) != 2 or lower is None or upper is None:
        return None
    (name, key, start), (response, other, end) = pair
    if (not isinstance(key, str) or not key or key != other or name + "_output" != response
            or start is None or end is None or not lower <= start <= end <= upper):
        return None
    return key, (start, end, upper)


def parse(events):
    stream = iter(events)
    header = next(stream, None)
    require(isinstance(header, dict), INVALID)
    if header.get("type") == "thread.started":
        return _exec(header, stream)
    meta = header.get("payload")
    require(header.get("type") == "session_meta" and isinstance(meta, dict), INVALID)
    session = _id(meta.get("id"))
    env = Environment()
    env.configure(version=meta.get("cli_version"), model=meta.get("model"))
    start = _time(meta) if "timestamp" in meta else _time(header)
    last_time = start
    started = finished = False
    values = turn = None
    audit = None
    samples = []
    calls, windows = [], []
    seen = Counter()
    timed = True
    for row in stream:
        require(isinstance(row, dict), INVALID)
        if row.get("type") == "response_item":
            item = row.get("payload")
            require(isinstance(item, dict), INVALID)
            name = item.get("type")
            if name in ("custom_tool_call", "custom_tool_call_output", "function_call", "function_call_output"):
                key = item.get("call_id")
                if isinstance(key, str):
                    seen[key] += 1
                if started and not finished and len(calls) < 3:
                    calls.append((name, key, timestamp(row.get("timestamp"))))
            continue
        if row.get("type") == "turn_context":
            context = row.get("payload", {})
            require(isinstance(context, dict), INVALID)
            env.configure(model=context.get("model"), effort=context.get("effort"))
            continue
        if row.get("type") in ("compacted", "world_state",
                               "inter_agent_communication_metadata"):
            continue
        if row.get("type") == "token_usage_record":
            # Newer rollouts also emit a second series for the same usage.
            # Check it independently, never add the two.
            entry = row.get("payload")
            require(isinstance(entry, dict) and entry.get("thread_id") == session
                    and started and entry.get("turn_id") == turn, INVALID)
            env.observe(entry.get("model"))
            audit = _tokens(entry.get("turn_token_usage"))
            require(audit == _tokens(entry.get("thread_token_usage")), COUNTERS)
            continue
        event = row.get("payload")
        require(row.get("type") == "event_msg" and isinstance(event, dict), INVALID)
        kind = event.get("type")
        require(isinstance(kind, str) and kind not in (
            "error", "turn_aborted", "task_aborted", "task_failed", "turn_failed", "stream_error"
        ), INVALID)
        if kind not in ("task_started", "token_count", "task_complete"):
            continue
        if kind == "token_count" and event.get("info") is None:
            # Rate-limit notifications can carry no usage.
            continue
        require(not finished, INVALID)
        lower = last_time
        ms = _time(row)
        if ms is not None:
            require(last_time is None or ms >= last_time, INVALID)
            last_time = ms
        if kind == "task_started":
            require(not started, INVALID)
            started = True
            turn = event.get("turn_id")
            if turn is not None:
                _id(turn)
            continue
        require(started, INVALID)
        if kind == "task_complete":
            require(values is not None and event.get("turn_id") == turn, INVALID)
            env.observe(event.get("model"))
            end = ms
            finished = True
            continue
        info = event["info"]
        require(isinstance(info, dict), COUNTERS)
        env.observe(info.get("model"))
        current = _tokens(info.get("total_token_usage"))
        if values is not None:
            require(all(a is None or b is None or a <= b for a, b in zip(values, current)), COUNTERS)
        if values is None or current[:3] != values[:3]:
            if ms is None:
                timed = False
            else:
                samples.append((ms, *current[:3]))
                if pair := _window(calls, lower, ms):
                    windows.append(pair)
        calls.clear()
        values = current
    require(finished, INVALID)
    require(audit is None or audit == values, COUNTERS)
    result = _result(session, values, start, end, samples if timed else [], env)
    if timed and windows:
        times = Counter(s[0] for s in samples)
        result["windows"] = [w for key, w in windows if seen[key] == 2 and times[w[2]] == 1]
    return result
