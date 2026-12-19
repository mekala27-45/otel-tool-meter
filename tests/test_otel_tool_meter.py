import json
import tempfile
import unittest
from pathlib import Path

from otel_tool_meter.monitor import BudgetExceededError, ToolCallMonitor, estimate_cost_usd
from otel_tool_meter.redactor import redact_value
from otel_tool_meter.tracer import export_otlp_json, format_traceparent, parse_traceparent


class TestRedactorAndTraceContext(unittest.TestCase):
    def test_redacts_secrets_emails_pans_and_sensitive_keys(self):
        payload = {
            "Authorization": "Bearer abcdef1234567890xyz",
            "note": "contact dev@example.com key=AKIAIOSFODNN7EXAMPLE card=4111 1111 1111 1111",
        }
        clean, count = redact_value(payload)
        self.assertEqual(clean["Authorization"], "[REDACTED:KEY]")
        self.assertNotIn("dev@example.com", clean["note"])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", clean["note"])
        self.assertNotIn("4111 1111 1111 1111", clean["note"])
        self.assertGreaterEqual(count, 4)

    def test_traceparent_roundtrip(self):
        tid = "0123456789abcdef0123456789abcdef"
        sid = "0123456789abcdef"
        header = format_traceparent(tid, sid, sampled=True)
        parsed_tid, parsed_sid, sampled = parse_traceparent(header)
        self.assertEqual((parsed_tid, parsed_sid, sampled), (tid, sid, True))


class TestMonitor(unittest.TestCase):
    def test_cost_calculation_and_budget_stop(self):
        self.assertAlmostEqual(estimate_cost_usd("frontier-large", 1_000_000, 0), 3.0)
        monitor = ToolCallMonitor(session_budget_usd=0.005)
        monitor.record_tool_call(
            session_id="s1",
            tool_name="sql_query",
            model="balanced-mid",
            input_tokens=1000,
            output_tokens=200,
            duration_ms=42.0,
        )
        with self.assertRaises(BudgetExceededError):
            monitor.record_tool_call(
                session_id="s1",
                tool_name="sql_query",
                model="frontier-large",
                input_tokens=2000,
                output_tokens=500,
                duration_ms=100.0,
            )

    def test_loop_detection_and_otlp_export(self):
        monitor = ToolCallMonitor(session_budget_usd=1.0, loop_repeat_threshold=3)
        for _ in range(3):
            monitor.record_tool_call(
                session_id="s-loop",
                tool_name="web_fetch",
                model="fast-small",
                input_tokens=100,
                output_tokens=50,
                duration_ms=20.0,
                arguments={"api_key": "should-never-appear"},
            )
        summary = monitor.summary()
        self.assertEqual(summary["loop_warnings"], 1)
        self.assertGreaterEqual(summary["total_redactions"], 3)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "out.json"
            export_otlp_json("svc", monitor.spans, p)
            text = p.read_text(encoding="utf-8")
            self.assertNotIn("should-never-appear", text)
            data = json.loads(text)
            self.assertEqual(len(data["resourceSpans"][0]["scopeSpans"][0]["spans"]), 3)


if __name__ == "__main__":
    unittest.main()
