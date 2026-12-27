import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from otel_tool_meter.capture_example import _experiment, _field_names, _report


class CaptureReportTests(unittest.TestCase):
    def test_export_order_does_not_pair_the_budget_stop_with_a_failure(self):
        def span(status, attempt, extra):
            return {
                "status": {"code": status},
                "attributes": [
                    {"key": "agent.retry.attempt", "value": {"intValue": attempt}},
                    extra,
                ],
            }

        stop = span(2, "0", {"key": "error.type", "value": {"stringValue": "budget_exceeded"}})
        failure = span(2, "0", {"key": "tool.args", "value": {"stringValue": "query"}})
        retry = span(1, "1", {"key": "session.id", "value": {"stringValue": "case"}})
        spans = [stop, retry, failure]
        payload = {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}
        fields = _field_names(payload)
        self.assertIn("error.type", fields["Budget stop"])
        self.assertIn("tool.args", fields["Failed search"])
        self.assertIn("session.id", fields["Successful retry"])
        spans.reverse()
        self.assertEqual(fields, _field_names(payload))
        spans.pop()
        with self.assertRaisesRegex(ValueError, "Missing stage"):
            _field_names(payload)
        spans.append(failure)
        with self.assertRaisesRegex(ValueError, "Duplicate stage"):
            _field_names(payload)

    def test_field_presence_comes_from_the_export_without_copying_unknown_names(self):
        baseline, limited = _experiment(True), _experiment(False)
        limited[1]["Successful retry"].update({"tool.args", "private attribute"})
        report = _report(baseline, limited)
        self.assertIn("tool.args</th><td>Present</td><td>Present</td>", report)
        self.assertNotIn("private attribute", report)

    def test_offline_report_keeps_json_output_and_refuses_to_replace_a_file(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "capture.html"
            command = [sys.executable, "-m", "otel_tool_meter.capture_example", "--html", str(output)]
            result = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout)["metadata_only"]["known_nusd"], 54000)
            report = output.read_text(encoding="utf-8")
            self.assertEqual(report.count("<details"), 3)
            self.assertEqual(report.count("session.id</th><td>Present</td><td>Omitted"), 3)
            self.assertEqual(report.count("54,000 nUSD"), 2)
            self.assertIn("Session in exception</th><td>Yes</td><td>No", report)
            self.assertNotIn("synthetic-", report)
            self.assertNotIn("<script", report)
            output.write_text("keep this", encoding="utf-8")
            result = subprocess.run(command, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_text(encoding="utf-8"), "keep this")
