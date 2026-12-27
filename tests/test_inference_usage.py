from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from otel_tool_meter.agent_example import example_spans
from otel_tool_meter.reconcile import reconcile
from otel_tool_meter.tracer import export_otlp_json


def batch(*spans):
    rows = [span.to_otlp_dict() for span in spans]
    return {"resourceSpans": [{"scopeSpans": [{"spans": rows}]}]}


class TestInferenceUsage(unittest.TestCase):
    def test_nested_agents_do_not_charge_twice_for_their_model_calls(self):
        spans = example_spans()
        original = batch(*spans)
        baseline = reconcile(original)
        self.assertEqual((baseline["priced"], baseline["known_nusd"]), (5, 60000))
        self.assertNotIn("outside_inference", baseline)

        repeat = batch(spans[1])
        report = reconcile(original, repeat, inference_only=True)
        self.assertEqual(report, reconcile(repeat, original, inference_only=True))
        self.assertEqual((report["priced"], report["outside_inference"]), (3, 2))
        self.assertEqual(report["duplicates"], 1)
        self.assertEqual((report["priced_input_tokens"], report["priced_output_tokens"]), (200, 0))
        self.assertEqual(report["known_nusd"], 30000)
        self.assertFalse(report["incomplete"])

    def test_operation_disagreement_is_a_conflict_before_filtering(self):
        chat = example_spans()[1]
        changed = deepcopy(chat)
        changed.attributes["gen_ai.operation.name"] = "invoke_agent"
        for rows in ((chat, changed), (changed, chat)):
            result = reconcile(batch(*rows), inference_only=True)
            self.assertEqual(result["excluded"]["conflict"], 1)
            self.assertEqual(result["known_nusd"], 0)
            self.assertTrue(result["incomplete"])
        self.assertEqual(reconcile(batch(chat, changed))["duplicates"], 1)

    def test_fetches_are_out_of_scope_and_each_inference_operation_counts(self):
        for op in ("chat", "generate_content", "text_completion", "realtime_inference"):
            with self.subTest(operation=op):
                inference, fetch = example_spans()[1:3]
                inference.attributes.update({
                    "gen_ai.operation.name": op, "gen_ai.usage.output_tokens": 2,
                    "agent.retry.attempt": 1,
                })
                fetch.attributes["gen_ai.operation.name"] = "fetch_response"
                result = reconcile(batch(inference, fetch), inference_only=True)
                self.assertEqual(result["priced_output_tokens"], 2)
                self.assertEqual(result["cost_nusd"]["successful_retry"], 11700)
                self.assertEqual(result["outside_inference"], 1)
                self.assertFalse(result["incomplete"])

    def test_missing_usage_and_malformed_operation_never_report_a_complete_zero(self):
        chat = example_spans()[1]
        chat.attributes = {"gen_ai.operation.name": "chat"}
        result = reconcile(batch(chat), inference_only=True)
        self.assertEqual(result["excluded"]["missing_usage"], 1)

        for bad in ({"intValue": "1"}, {"stringValue": " "}, {"stringValue": " chat "}):
            payload = batch(example_spans()[1])
            attrs = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"]
            attrs[0]["value"] = bad
            self.assertEqual(reconcile(payload, inference_only=True)["excluded"]["invalid_fields"], 1)
        payload = batch(example_spans()[1])
        attrs = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"]
        attrs.append(deepcopy(attrs[0]))
        self.assertEqual(reconcile(payload, inference_only=True)["excluded"]["invalid_fields"], 1)

    def test_strict_inference_keeps_a_preflight_budget_stop_separate(self):
        stop = example_spans()[0]
        stop.status = "ERROR"
        stop.attributes = {"gen_ai.request.model": "fast-small", "error.type": "budget_exceeded"}
        with TemporaryDirectory() as folder:
            path = export_otlp_json("demo", [stop, *example_spans()[1:]], Path(folder) / "usage.json")
            command = [sys.executable, "-m", "otel_tool_meter.reconcile", "--inference-only", "--strict"]
            result = subprocess.run([*command, str(path)], capture_output=True, text=True, check=True)
        report = json.loads(result.stdout)
        self.assertEqual(report["budget_stops"], 1)
        self.assertEqual(report["known_nusd"], 30000)
        self.assertFalse(report["incomplete"])

    def test_strict_mode_distinguishes_untyped_usage_from_unrelated_spans(self):
        untyped, unrelated = example_spans()[1:3]
        del untyped.attributes["gen_ai.operation.name"]
        unrelated.attributes = {"http.request.method": "POST"}
        with TemporaryDirectory() as folder:
            path = export_otlp_json("private-service", [untyped, unrelated], Path(folder) / "usage.json")
            command = [sys.executable, "-m", "otel_tool_meter.reconcile", "--inference-only", "--strict"]
            run = subprocess.run([*command, str(path)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 1, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["excluded"]["missing_operation"], 1)
        self.assertEqual(report["unrelated"], 1)
        self.assertEqual(report["known_nusd"], 0)
        self.assertNotIn("private-service", run.stdout)
        self.assertNotIn(untyped.trace_id, run.stdout)
