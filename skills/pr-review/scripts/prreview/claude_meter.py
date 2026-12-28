"""Read only accounting fields from a single Claude CLI JSON or stream-json job."""

import math

from .core import require
from .meter_common import Environment, count, timestamp

FIELDS = ("input_tokens", "cache_creation_input_tokens", "output_tokens", "cache_read_input_tokens")
MODEL_FIELDS = ("inputTokens", "cacheCreationInputTokens", "outputTokens", "cacheReadInputTokens")
INVALID = "Claude の使用量の形式が不正です。"


def _counts(usage):
    require(isinstance(usage, dict), INVALID)
    return tuple(count(usage.get(k)) for k in FIELDS)


def _thinking(usage, models, output):
    """Only final counters count. Intermediate estimates are not measurements."""
    values = set()
    details = usage.get("output_tokens_details")
    if isinstance(details, dict) and "thinking_tokens" in details:
        values.add(count(details["thinking_tokens"]))
    if models and all("thinkingTokens" in m for m in models.values()):
        values.add(sum(count(m["thinkingTokens"]) for m in models.values()))
    require(len(values) <= 1 and all(n <= output for n in values), INVALID)
    return next(iter(values), None)


def _result(event, env):
    require(event.get("subtype") == "success" and event.get("is_error") is False,
            "Claude の正常終了を確認できません。")
    totals = _counts(event.get("usage"))
    models = event.get("modelUsage")
    if models:
        require(isinstance(models, dict) and all(isinstance(m, dict) for m in models.values()), INVALID)
        for name, model in models.items():
            env.observe(name)
            env.observe(model.get("canonicalModel"))
        for key, total in zip(MODEL_FIELDS, totals):
            if all(key in m for m in models.values()):
                require(sum(count(m[key]) for m in models.values()) == total,
                        "Claude のモデル別使用量と合計が一致しません。")
    duration = event.get("duration_ms")
    cost = event.get("total_cost_usd")
    if duration is not None:
        count(duration)
    if cost is not None:
        require(type(cost) in (float, int) and 0 <= cost <= 10**16 and math.isfinite(cost), INVALID)
    plain, written, output, cached = totals
    thinking = _thinking(event["usage"], models, output)
    return dict(**env.report(thinking), session=event["session_id"], input=count(plain + written), output=output,
                cached=cached, cache_write=written, duration_ms=duration, cost_usd=cost, samples=[])


def _samples(result, messages):
    """An assistant event can be one content block, with partial output usage."""
    plain = written = output = cached = 0
    rows = []
    for at, (i, w, o, c) in messages.values():
        if at is None or (rows and at < rows[-1][0]):
            return
        plain += i
        written += w
        output += o
        cached += c
        rows.append((at, plain + written, output, cached))
    if not rows or (plain + written, written, cached) != (
        result["input"], result["cache_write"], result["cached"]
    ):
        return
    if output == result["output"]:
        result["samples"] = rows
    else:
        result["input_samples"] = [(at, i, None, c) for at, i, _, c in rows]


def parse(events):
    """The successful final result is authoritative. Never sum assistant blocks."""
    session = result = active = None
    env = Environment()
    assistants, streamed = {}, {}
    timed = True
    if isinstance(events, dict):
        events = [events]
    for event in events:
        require(isinstance(event, dict) and isinstance(event.get("type"), str), INVALID)
        kind = event["type"]
        if "session_id" in event or kind in ("result", "assistant", "stream_event"):
            sid = event.get("session_id")
            require(isinstance(sid, str) and 0 < len(sid) <= 256 and sid.isprintable() and sid.strip(),
                    "Claude の実行 ID を確認できません。")
            require(session is None or session == sid, "複数の Claude 実行が混在しています。")
            session = sid
        if kind == "system" and event.get("subtype") == "init":
            require(result is None, INVALID)
            env.configure(version=event.get("claude_code_version"), model=event.get("model"),
                          effort=event.get("effort"))
        if kind not in ("result", "assistant", "stream_event"):
            continue
        require(result is None, "Claude の完了記録が重複しているか、完了後に追加の応答があります。")
        if kind == "result":
            result = _result(event, env)
            continue
        if event.get("parent_tool_use_id") is not None:
            timed = False
            continue
        at = timestamp(event.get("timestamp"))
        if kind == "assistant":
            message = event.get("message")
            require(isinstance(message, dict), INVALID)
            env.observe(message.get("model"))
            key = message.get("id")
            if not isinstance(key, str) or not key or message.get("usage") is None:
                timed = False
                continue
            counts = _counts(message["usage"])
            if key in assistants and assistants[key][1] != counts:
                timed = False
            # Attribute a response to its first block, including parallel calls
            # issued by that same response after an earlier tool has returned.
            assistants.setdefault(key, (at, counts))
            continue

        # With partial messages enabled, output_tokens in a delta is cumulative
        # within that message. Keep only its final value, never its content.
        part = event.get("event")
        require(isinstance(part, dict), INVALID)
        if part.get("type") == "message_start":
            message = part.get("message")
            require(isinstance(message, dict), INVALID)
            env.observe(message.get("model"))
            key = message.get("id")
            if active is not None or not isinstance(key, str) or not key or key in streamed:
                timed = False
                continue
            active = key, at, _counts(message.get("usage"))
        elif part.get("type") == "message_delta" and active:
            usage = part.get("usage")
            if isinstance(usage, dict) and "output_tokens" in usage:
                key, first, (i, w, _, c) = active
                active = key, first, (i, w, count(usage["output_tokens"]), c)
        elif part.get("type") == "message_stop" and active:
            key, first, counts = active
            streamed[key] = first, counts
            active = None

    require(result is not None, "Claude の完了記録がありません。")
    if timed and active is None:
        if streamed:
            # Some streams only timestamp the assistant blocks. A message ID
            # can provide its own timestamp, never that of an adjacent message.
            for key, (at, counts) in streamed.items():
                if at is None and key in assistants:
                    streamed[key] = (assistants[key][0], counts)
            _samples(result, streamed)
        if not result["samples"]:
            _samples(result, assistants)
    return result
