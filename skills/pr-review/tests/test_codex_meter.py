"""Synthetic usage-only records for both Codex formats. Nothing is executed."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import codex_meter as meter
from prreview.core import Problem


def ts(second):
    return f"1970-01-01T00:00:{second:02d}Z"


def event(kind, second, **fields):
    return dict(type="event_msg", timestamp=ts(second), payload=dict(type=kind, **fields))


def tool(second, kind="function_call", key="private-call"):
    return dict(type="response_item", timestamp=ts(second), payload=dict(type=kind, call_id=key))


def tokens(second, **fields):
    totals = dict(input_tokens=80, cached_input_tokens=40, cache_write_input_tokens=2,
                  output_tokens=20, total_tokens=100, reasoning_output_tokens=7)
    totals.update(fields)
    return event("token_count", second, info=dict(total_token_usage=totals))


META = dict(type="session_meta", timestamp=ts(1), payload=dict(timestamp=ts(0), id="synthetic"))
START = event("task_started", 1, turn_id="turn")
END = event("task_complete", 10, turn_id="turn")
FINAL = tokens(8, input_tokens=115, cached_input_tokens=67, output_tokens=40, total_tokens=155)
EXEC = [dict(type="thread.started", thread_id="test"), dict(type="turn.started"),
        dict(type="turn.completed", usage=dict(input_tokens=101, cached_input_tokens=80, output_tokens=30))]


class CodexUsage(unittest.TestCase):
    def test_secondary_counters_check_not_add(self):
        totals = FINAL["payload"]["info"]["total_token_usage"].copy()
        audit = dict(type="token_usage_record", payload=dict(thread_id="synthetic", turn_id="turn",
                     turn_token_usage=totals, thread_token_usage=totals))
        events = [META, START, dict(type="world_state"), FINAL, audit, END,
                  dict(type="inter_agent_communication_metadata")]
        self.assertEqual(meter.parse(events)["input"], 48)
        totals["cached_input_tokens"] -= 1
        with self.assertRaises(Problem):
            meter.parse(events)

    def test_cumulative_records_and_repeated_totals(self):
        log = [META, START, event("token_count", 2, info=None), tokens(3), tokens(4),
               dict(type="turn_context"), FINAL, FINAL, END]
        report = meter.parse(iter(log))
        self.assertEqual(report, dict(session="synthetic", input=48, cached=67, output=40,
                                      cache_write=2, cost_usd=None, duration_ms=10000, bounds=(0,10000),
                                      model=None, models=[], model_status="unknown", cli_version=None,
                                      effort=None, thinking_tokens=7,
                                      samples=[(3000,40,20,40), (8000,48,40,67)]))

    def test_turn_context_cannot_substitute_for_billed_model(self):
        meta = dict(META, payload=dict(META["payload"], cli_version="1.2.3-alpha.4"))
        context = dict(type="turn_context", payload={"model":"gpt-9.1-test", "effort":"high"})
        no_usage_model = meter.parse([meta, START, context, FINAL, END])
        self.assertEqual(no_usage_model["model_status"], "unknown")
        self.assertIsNone(no_usage_model["model"])
        self.assertEqual(no_usage_model["effort"], "high")
        self.assertEqual(no_usage_model["cli_version"], "1.2.3-alpha.4")
        totals = FINAL["payload"]["info"]["total_token_usage"]
        def audit(name):
            return dict(type="token_usage_record",payload=dict(
                thread_id="synthetic",turn_id="turn",model=name,
                turn_token_usage=totals,thread_token_usage=totals))
        a, b = audit("gpt-9.1-test"), audit("gpt-9.2-test")
        measured = meter.parse([meta, START, context, a, FINAL, END])
        self.assertEqual(measured["model_status"], "ok")
        self.assertEqual(measured["model"], "gpt-9.1-test")
        self.assertEqual(measured["thinking_tokens"], 7)
        self.assertEqual(measured["output"],40)
        self.assertEqual(meter.parse([meta, START, context, b, FINAL, END])["model_status"],"mismatch")
        mixed = meter.parse([meta, START, context, b, a, FINAL, END])
        self.assertEqual(mixed["models"], ["gpt-9.1-test","gpt-9.2-test"])
        self.assertIsNone(mixed["model"])
        self.assertEqual(mixed["model_status"], "mixed")
        for name in ("gpt-9-test\nbad", "private/path", "name@example.invalid"):
            with self.assertRaises(Problem) as cm:
                meter.parse([meta, START, audit(name), FINAL, END])
            self.assertNotIn(name, str(cm.exception))

    def test_single_calls_bind_to_the_next_counter_only(self):
        for action in ("custom_tool_call", "function_call"):
            with self.subTest(action=action):
                calls = [tool(4, action), tool(8, action + "_output")]
                result = meter.parse([META, START, tokens(2), *calls, FINAL, END])
                self.assertEqual(result["windows"], [(4000,8000,8000)])
                self.assertNotIn("private-call", str(result))

    def test_ambiguous_calls_never_decorate_a_phase(self):
        a = tool(3)
        b = tool(6, "function_call_output")
        for block in [[a], [b], [a, b, b], [a, tool(6, "function_call_output","other")],
                      [a, tokens(5), b], [a, tool(6,"custom_tool_call_output")],
                      [a, dict(b, timestamp=None)], [tool(7), b],
                      [a, b, tokens(8)], [a, b, tokens(6), tool(7), b]]:
            result = meter.parse([META, START, *block, FINAL, END])
            self.assertFalse(result.get("windows"))
            self.assertEqual(result["input"], 48)

    def test_missing_timestamps_do_not_produce_phase_measurements(self):
        result = meter.parse([META, START, dict(tokens(3), timestamp=None), FINAL, END])
        self.assertEqual(result["samples"], [])
        self.assertEqual(result["output"], 40)

    def test_reject_invalid_counters(self):
        for bad in [dict(input_tokens=True), dict(cached_input_tokens=81),
                    dict(reasoning_output_tokens=21), dict(reasoning_output_tokens=False),
                    dict(cached_input_tokens=None), dict(output_tokens=-1), dict(output_tokens="20"),
                    dict(total_tokens=101), dict(cache_write_input_tokens=41),
                    dict(input_tokens=80.0), dict(cache_write_input_tokens=-1)]:
            with self.subTest(bad=bad), self.assertRaises(Problem):
                meter.parse([META, START, tokens(3, **bad), END])

    def test_reject_mixed_incomplete_failed_or_reset_runs(self):
        good = [META, START, FINAL, END]
        for log in [[], [None], [META], [START, FINAL, END], [META, START, END], good[:-1], good+good,
                    [META, START, FINAL, tokens(9), END], [META, START, tokens(10), FINAL, END],
                    [META, START, FINAL, event("task_complete",10,turn_id="other")],
                    [META, START, START, FINAL, END], [META, START, FINAL, event("error",9), END],
                    [META, START, FINAL, event("turn_aborted",9), END],
                    [META, START, event("token_count",2,info={}),FINAL, END],
                    [META, START, dict(type="event_msg",payload="private-text"),FINAL,END],
                    [META, START, FINAL, END, tokens(11)]]:
            with self.assertRaises(Problem) as exc:
                meter.parse(log)
            self.assertNotIn("private-text", str(exc.exception))

    def test_exec_json_total_only(self):
        result = meter.parse([*EXEC[:2], dict(type="item.completed"), EXEC[2]])
        self.assertEqual(result, dict(session="test", input=21, output=30, cached=80,
                                      model=None, models=[], model_status="unknown", cli_version=None,
                                      effort=None, thinking_tokens=None,
                                      cache_write=None, duration_ms=None, cost_usd=None, samples=[], bounds=(None,None)))
        exact = meter.parse([dict(EXEC[0], cli_version="1.2.3"), EXEC[1],
                             dict(EXEC[2], model="gpt-9-test", usage=dict(EXEC[2]["usage"],
                                  reasoning_output_tokens=0))])
        self.assertEqual(exact["model"], "gpt-9-test")
        self.assertEqual(exact["thinking_tokens"], 0)
        self.assertEqual(exact["cli_version"], "1.2.3")
        for invalid in [EXEC[:-1], EXEC+EXEC, [EXEC[0],EXEC[2]], EXEC[:2]+[dict(type="turn.failed")],
                        EXEC+[dict(type="error")], EXEC[:2]+[dict(EXEC[2], usage={})]]:
            with self.assertRaises(Problem):
                meter.parse(invalid)


if __name__ == "__main__":
    unittest.main()
