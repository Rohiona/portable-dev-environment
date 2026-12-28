"""Ingest one dedicated reviewer stream. No file discovery or model launch."""

import json
import os
import re

from .core import Problem, digest, load, require
from .meter_common import timestamp

PROVIDERS = ("codex", "claude")
ENVIRONMENT = ("model", "models", "model_status", "cli_version", "effort", "thinking_tokens")
INVALID = "使用量の記録が不正です。1回分の完了済み JSONL を指定してください。"
LIMIT = 16 * 1024 * 1024


def _unique(items):
    obj = {}
    for key, value in items:
        require(key not in obj, INVALID)
        obj[key] = value
    return obj


def _events(stream):
    # Consume event-by-event, with a bounded record size even for a broken pipe.
    size = 0
    for _ in range(100_000):
        line = stream.readline(LIMIT + 1)
        if not line:
            return
        size += len(line)
        require(len(line) <= LIMIT and size <= 256 * 1024 * 1024, "使用量の記録が大きすぎます。")
        if line.strip():
            yield json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
    raise Problem("使用量の記録が多すぎます。")


def read(provider, stream, *, session=None):
    # Read through EOF *before* taking any review locks. The producing process
    # may still need to call submit, probe, etc., while this command is waiting.
    from . import claude_meter, codex_meter

    require(provider in PROVIDERS, INVALID)
    try:
        parser = codex_meter if provider == "codex" else claude_meter
        data = parser.parse(_events(stream))
        expected = session or os.environ.get("PR_REVIEW_USAGE_SESSION")
        require(expected is None or data["session"] == expected, "計測対象と実行 ID が異なります。")
        data["job"] = digest((provider + "\0" + data.pop("session")).encode())
        data["provider"] = provider
        return data
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError, RecursionError):
        # Decoder failures and exception text can contain the prompt or a PR.
        raise Problem(INVALID) from None


def _boundary(run, data):
    """Return the cumulative sample for the model response making the submission."""
    path = run / "done.json"
    if not path.is_file():
        return None, "no_submission"
    require(not path.is_symlink(), INVALID)
    date = load(path).get("time")
    start = timestamp(date)
    if start is None:
        return None, "no_time"
    # Older reviews used whole seconds. Only split if the entire range is
    # consistent with a single model response.
    end = start if re.search(r":\d\d\.\d{3,}", date) else start + 999
    samples = data["samples"] or data.get("input_samples", [])
    first, last = data.get("bounds", (None, None))
    if data["provider"] == "claude" and samples:
        first = samples[0][0]
    require((first is None or first <= end) and (last is None or last >= start),
            "提出時刻が実行の時間外です。対象の回を確認してください。")
    if not samples:
        return None, "no_steps"
    if data["provider"] == "codex":
        # In a rollout the usage event follows the tool result. Never take the
        # last counter before submit, which would charge its output to verification.
        matches = [t for a, b, t in data.get("windows", []) if a <= end and b >= start]
        if len(matches) != 1:
            return None, "ambiguous"
        cut = [s for s in samples if s[0] == matches[0]]
    else:
        # Claude's message counters precede tool execution. All blocks from one
        # model response belong to one side of the boundary.
        if any(start <= s[0] <= end for s in samples):
            return None, "ambiguous"
        cut = [s for s in samples if s[0] < start][-1:]
    if len(cut) != 1 or cut[0][0] >= samples[-1][0]:
        return None, "ambiguous"
    return cut[0], "complete" if cut[0][2] is not None else "input_only"


def summarize(run, data):
    """Keep accounting and validated environment fields, never the source stream."""
    fresh, output, cached = data["input"], data["output"], data["cached"]
    point, split = _boundary(run, data)
    total = dict(input=fresh, output=output, total=fresh + output)
    record = dict(provider=data["provider"], job=data["job"], split=split,
                  duration_ms=data["duration_ms"], cost_usd=data["cost_usd"],
                  cache_read=cached, cache_write=data["cache_write"],
                  gross_tokens=fresh + output + cached, tokens=dict(all=total))
    record.update({key: data.get(key) for key in ENVIRONMENT})
    from .trial import condition
    record["condition"] = condition(run, record)
    if point:
        _, i, o, c = point
        require(0 <= i <= fresh and 0 <= c <= cached and (o is None or 0 <= o <= output), INVALID)
        record["tokens"]["materials"] = dict(input=i, output=o, total=None if o is None else i+o)
        after = None if o is None else output-o
        record["tokens"]["scripts"] = dict(input=fresh-i, output=after,
                                            total=None if after is None else fresh-i+after)
        record["cache_by_phase"] = dict(materials=c, scripts=cached-c)
    return record
