from copy import deepcopy
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from otel_tool_meter.reconcile import reconcile
from otel_tool_meter.reconcile_example import write_example
from otel_tool_meter.tracer import ToolSpan


def batch(*rows):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(rows)}]}]}


def row():
    return ToolSpan("call", "a" * 32, "b" * 16, None, 0, 1, "OK", {
        "gen_ai.request.model": "fast-small",
        "gen_ai.usage.input_tokens": 1,
        "gen_ai.usage.output_tokens": 0,
    }).to_otlp_dict()


class TestReconciliation(unittest.TestCase):
    def test_real_exporter_budget_stop_and_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_example(Path(tmp))
            a, b = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
        report = reconcile(a, b)
        self.assertEqual(report, reconcile(b, a))
        self.assertEqual(report["observations"], 7)
        self.assertEqual(report["duplicates"], 1)
        self.assertEqual(report["excluded"]["conflict"], 1)
        self.assertEqual(report["budget_stops"], 1)
        self.assertEqual(report["priced"], 3)
        self.assertTrue(report["incomplete"])
        self.assertEqual(report["cost_nusd"], {
            "ordinary": 0, "first_failure": 27_000, "failed_retry": 72_000,
            "successful_retry": 120_000, "unset": 0,
        })
        self.assertEqual(report["known_nusd"], 219_000)
        # Read the exported charges directly for the naive baseline.
        naive = sum(round(attr["value"]["doubleValue"] * 10**9)
                    for doc in (a, b)
                    for span in doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
                    for attr in span["attributes"] if attr["key"] == "gen_ai.cost_usd")
        self.assertEqual(naive, 801_000)

    def test_all_orders_of_conflicting_repeats(self):
        a = row()
        b = row()
        b["status"]["code"] = 2
        for order in itertools.permutations([a, a, b, b]):
            out = reconcile(batch(*order))
            self.assertEqual(out["duplicates"], 2)
            self.assertEqual(out["excluded"]["conflict"], 1)
            self.assertEqual(out["known_nusd"], 0)

    def test_semantic_equality_and_sub_micro_amounts(self):
        a = row()
        b = deepcopy(a)
        b["spanId"] = "B" * 16
        b["attributes"][1]["value"]["intValue"] = 1
        b["attributes"].reverse()
        b["attributes"].append({"key": "note", "value": {"stringValue": "private"}})
        out = reconcile(batch(a, b))
        self.assertEqual(out["cost_nusd"]["ordinary"], 150)
        self.assertEqual(out["duplicates"], 1)
        self.assertFalse(out["incomplete"])
        for field in ("private", a["traceId"], a["spanId"], "fast-small"):
            self.assertNotIn(field, json.dumps(out))

    def test_same_span_id_different_traces(self):
        self.assertEqual(reconcile(batch(row(), dict(row(), traceId="c"*32)))["priced"], 2)

    def test_unset_is_not_a_confirmed_recovery(self):
        a = row()
        a["attributes"].append({"key": "agent.retry.attempt", "value": {"intValue": "2"}})
        del a["status"]
        self.assertEqual(reconcile(batch(a))["cost_nusd"]["unset"], 150)

    def test_bad_ids_drop_individual_rows(self):
        for trace in (None, "a"*31, "z"*32, "0"*32, "a"*32+"\n", []):
            self.assertEqual(reconcile(batch(dict(row(), traceId=trace)))["invalid_ids"], 1)
        self.assertEqual(reconcile(batch(dict(row(), spanId="0"*16)))["invalid_ids"], 1)

    def test_invalid_counts_never_price(self):
        for value in (True, None, 0.5, -1, "12.5", "-1", "²", "9"*5000, 2**63):
            a = row()
            a["attributes"][1]["value"] = {"intValue": value}
            out = reconcile(batch(a))
            self.assertEqual(out["excluded"]["invalid_fields"], 1)
            self.assertEqual(out["known_nusd"], 0)
            self.assertEqual(reconcile(batch(row(), a))["excluded"]["conflict"], 1)

    def test_malformed_attempt_duplicate_attribute_and_bad_status(self):
        a = row()
        a["attributes"].append({"key": "agent.retry.attempt", "value": {"boolValue": True}})
        b = row()
        b["attributes"].append(b["attributes"][0])
        for span in (a, b, dict(row(), status={"code": True}), dict(row(), status=None)):
            self.assertEqual(reconcile(batch(span))["excluded"]["invalid_fields"], 1)

    def test_partial_records_and_unknown_rates(self):
        a = row()
        a["attributes"][0]["value"]["stringValue"] = "unlisted"
        self.assertEqual(reconcile(batch(a))["excluded"]["unpriced"], 1)
        for index, reason in [(0, "missing_model"), (1, "missing_usage"), (2, "missing_usage")]:
            b = row()
            b["attributes"].pop(index)
            self.assertEqual(reconcile(batch(b))["excluded"][reason], 1)
        other = dict(row(), attributes=[])
        self.assertEqual(reconcile(batch(other))["unrelated"], 1)
        self.assertEqual(reconcile(batch(row(), other))["excluded"]["conflict"], 1)

    def test_cli_reports_incomplete_and_invalid_input(self):
        def run(*files):
            return subprocess.run([sys.executable, "-m", "otel_tool_meter.reconcile",
                                   "--strict", *files], capture_output=True, text=True)

        with tempfile.TemporaryDirectory() as tmp:
            a, b = write_example(Path(tmp))
            self.assertEqual(run(a).returncode, 0)
            result = run(a, b)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["known_nusd"], 219_000)
            for invalid in ('{"private": true}', "private", '{"resourceSpans": [1]}'):
                a.write_text(invalid, encoding="utf-8")
                result = run(a)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("private", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
