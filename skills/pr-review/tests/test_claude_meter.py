"""Synthetic Claude CLI accounting events. No calls to a model or a CLI."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview.claude_meter import parse
from prreview.core import Problem


def usage(i=3, w=11, o=5, c=8):
    return dict(input_tokens=i, cache_creation_input_tokens=w, output_tokens=o,
                cache_read_input_tokens=c)


def event(kind, second=1, **extra):
    return dict(type=kind, session_id="test", timestamp=f"1970-01-01T00:00:{second:02}Z", **extra)


def result():
    return event("result", 8, subtype="success", is_error=False, usage=usage(),
                 duration_ms=7500, total_cost_usd=0.125, result="ignored text")


def assistant(key, second, counters):
    return event("assistant", second, message={"id":key, "usage":counters})


def part(kind, second, **extra):
    return event("stream_event", second, event=dict(type=kind, **extra))


class ClaudeMeter(unittest.TestCase):
    def test_json_and_stream_totals(self):
        expected = dict(session="test", input=14, output=5, cached=8, cache_write=11,
                        model=None, models=[], model_status="unknown", cli_version=None,
                        effort=None, thinking_tokens=None,
                        duration_ms=7500, cost_usd=0.125, samples=[])
        self.assertEqual(parse(result()), expected)
        self.assertEqual(parse(iter([event("system"), result(), event("system", 9)])), expected)
        minimal = result()
        del minimal["duration_ms"], minimal["total_cost_usd"]
        self.assertEqual(parse(minimal), dict(expected, duration_ms=None, cost_usd=None))

    def test_real_model_and_final_thinking_counters(self):
        init = event("system", subtype="init", model="sonnet", claude_code_version="1.2.3")
        init_only = parse([dict(init,model="claude-sonnet-9-1"),result()])
        self.assertEqual(init_only["model_status"], "unknown")
        self.assertIsNone(init_only["model"])
        self.assertIsNone(init_only["thinking_tokens"])
        self.assertEqual(init_only["cli_version"],"1.2.3")
        final = result()
        details = {"thinking_tokens":3}
        final["usage"]["output_tokens_details"] = details
        final["modelUsage"] = {"claude-sonnet-9-1":{"thinkingTokens":3,"outputTokens":5}}
        estimation = event("system",subtype="thinking_tokens",estimated=300)
        self.assertIsNone(parse([estimation,result()])["thinking_tokens"])
        actual = parse([init,estimation,final])
        self.assertEqual(actual["model_status"], "ok")
        self.assertEqual(actual["model"], "claude-sonnet-9-1")
        self.assertEqual(actual["thinking_tokens"],3)
        self.assertEqual(actual["output"],5)
        self.assertEqual(parse([dict(init,model="claude-sonnet-9-2"), final])["model_status"],
                         "mismatch")
        self.assertEqual(parse([dict(init,model="opus"), final])["model_status"], "mismatch")
        for bad in (4,-1,True):
            details["thinking_tokens"] = bad
            with self.assertRaises(Problem):
                parse(final)
        details["thinking_tokens"] = 0
        del final["modelUsage"]
        self.assertEqual(parse(final)["thinking_tokens"], 0)
        details["thinking_tokens"] = 6
        with self.assertRaises(Problem):
            parse(final)

    def test_drift_and_unsafe_labels(self):
        first = assistant("a",1,usage())
        first["message"]["model"] = "claude-sonnet-9-2"
        final = dict(result(),modelUsage={"claude-sonnet-9-1":{"thinkingTokens":3}})
        seen = parse([first,final])
        self.assertEqual(seen["model_status"],"mixed")
        self.assertIsNone(seen["model"])
        self.assertEqual(seen["models"],["claude-sonnet-9-1","claude-sonnet-9-2"])
        self.assertEqual(seen["thinking_tokens"],3)
        for bad in ({"model":"../../private-label"},{"claude_code_version":"1.2.3 private-label"},
                    {"effort":"private-label"}):
            with self.assertRaises(Problem) as cm:
                parse([event("system",subtype="init",**bad),final])
            self.assertNotIn("private-label",str(cm.exception))

    def test_multiple_blocks_deduplicated_and_reconciled(self):
        first = assistant("a", 1, usage(2, 3, 4, 5))
        duplicate = assistant("a", 2, usage(2, 3, 4, 5))
        second = assistant("b", 3, usage(1, 8, 1, 3))
        self.assertEqual(parse([first, duplicate, second, result()])["samples"],
                         [(1000,5,4,5), (3000,14,5,8)])
        second["message"]["usage"]["output_tokens"] = 0
        report = parse([first, second, result()])
        self.assertEqual(report["samples"], [])
        self.assertEqual(report["input_samples"], [(1000,5,None,5), (3000,14,None,8)])
        self.assertEqual(report["output"], 5)
        second["message"]["usage"]["cache_creation_input_tokens"] = 9
        self.assertNotIn("input_samples", parse([first, second, result()]))

    def test_unknown_or_ambiguous_timing_never_yields_an_allocation(self):
        turn = assistant("a", 1, usage())
        for bad in [dict(turn, timestamp=None), dict(turn, timestamp="invalid"),
                    dict(turn, parent_tool_use_id="child")]:
            report = parse([bad, result()])
            self.assertEqual(report["samples"], [])
            self.assertNotIn("input_samples", report)
        self.assertFalse(parse([assistant("a", 1, usage(i=2)), turn, result()])["samples"])

    def test_partial_delta_is_a_message_total(self):
        rows = [
            part("message_start", 1, message=dict(id="a", usage=usage(o=1))),
            part("message_delta", 2, usage={"output_tokens": 3}),
            part("message_delta", 3, usage={"output_tokens": 5}),
            part("message_stop", 4),
            assistant("a", 5, usage(o=1)),
            result(),
        ]
        self.assertEqual(parse(rows)["samples"], [(1000,14,5,8)])
        same_message = assistant("a", 2, usage(o=1))
        linked = [dict(rows[0], timestamp=None), same_message, *rows[1:]]
        self.assertEqual(parse(linked)["samples"], [(2000,14,5,8)])
        del rows[3]
        self.assertFalse(parse(rows)["samples"])

    def test_failed_incomplete_duplicate_and_mixed_jobs(self):
        for events in [
            [], [{}], [result(), result()], [event("system")],
            [event("system"), dict(result(), session_id="another")],
            [dict(result(), session_id=" ")], [dict(result(), subtype="error")],
            [dict(result(), is_error=True)], [dict(result(), is_error=0)],
            [dict(result(), usage={})], [dict(result(), usage=usage(c=-1))],
            [dict(result(), usage=usage(w=2.5))], [dict(result(), usage=usage(o=True))],
            [dict(result(), duration_ms=-1)], [dict(result(), total_cost_usd=float("nan"))],
            [dict(result(), total_cost_usd=10**500)], [dict(result(), total_cost_usd=False)],
            [dict(result(), modelUsage={"model": {"outputTokens":6}})],
        ]:
            with self.subTest(events=events), self.assertRaises(Problem) as caught:
                parse(events)
            self.assertNotIn("ignored text",str(caught.exception))


if __name__ == "__main__":
    unittest.main()
