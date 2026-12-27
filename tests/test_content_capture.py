import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from otel_tool_meter.capture_example import run
from otel_tool_meter.monitor import BudgetExceededError, ToolCallMonitor
from otel_tool_meter.reconcile import reconcile
from otel_tool_meter.tracer import export_otlp_json, span_as_dict


class ContentCaptureTests(unittest.TestCase):
    def setUp(self):
        self.call = {
            "session_id": "synthetic-session-coral",
            "tool_name": "search",
            "model": "fast-small",
            "input_tokens": 100,
            "output_tokens": 20,
            "duration_ms": 12,
            "arguments": {"query": ["synthetic-query-iris"], "token": "synthetic-token"},
            "result_preview": "synthetic-preview-mint",
        }

    def export(self, monitor):
        with TemporaryDirectory() as directory:
            path = export_otlp_json("example", monitor.spans, Path(directory) / "trace.json")
            return json.loads(path.read_text(encoding="utf-8"))

    def test_example_preserves_costs_and_removes_the_three_markers(self):
        baseline, limited = run(True), run(False)
        self.assertEqual(baseline.pop("marker_occurrences"), 7)
        self.assertEqual(limited.pop("marker_occurrences"), 0)
        self.assertTrue(baseline.pop("exception_has_session"))
        self.assertFalse(limited.pop("exception_has_session"))
        self.assertEqual(baseline, limited)
        self.assertEqual(limited["known_nusd"], 54000)

    def test_content_disabled_omits_payloads_before_storage_and_export(self):
        monitor = ToolCallMonitor(capture_content=False, session_budget_usd=0.0001)
        first = monitor.record_tool_call(**self.call, status="ERROR")
        second = monitor.record_tool_call(
            **self.call, retry_attempt=1, parent_span_id=first.span_id
        )
        self.assertEqual(first.trace_id, second.trace_id)
        self.assertEqual(second.parent_span_id, first.span_id)
        with self.assertRaises(BudgetExceededError) as stop:
            monitor.record_tool_call(**dict(self.call, input_tokens=1000))
        self.assertNotIn("synthetic-", str(stop.exception))
        self.assertIn("0.000100", str(stop.exception))
        for span in monitor.spans:
            self.assertTrue({"session.id", "tool.args", "tool.result_preview"}.isdisjoint(span.attributes))
            self.assertNotIn("synthetic-", json.dumps(span_as_dict(span)))
        payload = self.export(monitor)
        self.assertNotIn("synthetic-", json.dumps(payload))
        report = reconcile(payload)
        self.assertFalse(report["incomplete"])
        self.assertEqual(report["budget_stops"], 1)
        self.assertEqual(report["priced"], 2)
        self.assertEqual(report["cost_nusd"]["first_failure"], 27000)
        self.assertEqual(report["cost_nusd"]["successful_retry"], 27000)

    def test_omitted_arguments_are_never_traversed(self):
        args = {}
        args["self"] = args
        monitor = ToolCallMonitor(capture_content=False)
        span = monitor.record_tool_call(**dict(self.call, arguments=args))
        self.assertEqual(span.redactions, 0)
        self.assertNotIn("tool.args", span.attributes)

    def test_defaults_preserve_redacted_fields(self):
        monitor = ToolCallMonitor()
        span = monitor.record_tool_call(**self.call)
        self.assertEqual(span.attributes["session.id"], self.call["session_id"])
        self.assertEqual(span.attributes["tool.args"]["token"], "[REDACTED:KEY]")
        self.assertEqual(span.attributes["tool.result_preview"], self.call["result_preview"])
        self.assertNotIn("agent.retry.attempt", span.attributes)

    def test_rejects_ambiguous_settings_and_retry_counts(self):
        for value in (0, "false", None):
            with self.subTest(value=value), self.assertRaises(TypeError):
                ToolCallMonitor(capture_content=value)
        monitor = ToolCallMonitor(capture_content=False)
        for value in (-1, True, 1.5, "1", 2**63):
            with self.subTest(attempt=value), self.assertRaises(ValueError):
                monitor.record_tool_call(**self.call, retry_attempt=value)
        self.assertEqual(monitor.summary()["sessions"], 0)

    def test_disabled_mode_refuses_free_text_status_and_parent_id(self):
        monitor = ToolCallMonitor(capture_content=False)
        for kwargs in ({"status": "failed on synthetic-query-iris"},
                       {"parent_span_id": "synthetic-query-iris"},
                       {"parent_span_id": "0" * 16}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError) as error:
                monitor.record_tool_call(**self.call, **kwargs)
            self.assertNotIn("synthetic-", str(error.exception))
        self.assertEqual(monitor.spans, [])

    def test_distinct_sessions_keep_separate_trace_ids_and_streaks(self):
        monitor = ToolCallMonitor(capture_content=False, loop_repeat_threshold=2)
        first = monitor.record_tool_call(**self.call)
        other = monitor.record_tool_call(**dict(self.call, session_id="another"))
        again = monitor.record_tool_call(**self.call)
        self.assertNotEqual(first.trace_id, other.trace_id)
        self.assertEqual(first.trace_id, again.trace_id)
        self.assertFalse(other.attributes["tool.loop_warning"])
        self.assertTrue(again.attributes["tool.loop_warning"])
        self.assertEqual(monitor.summary()["by_tool"]["search"]["p95_ms"], 12.0)


if __name__ == "__main__":
    unittest.main()
