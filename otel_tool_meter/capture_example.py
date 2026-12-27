"""Check what leaves the process for the same three synthetic tool calls."""

import argparse
import json
from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory

from .monitor import BudgetExceededError, ToolCallMonitor
from .reconcile import reconcile
from .tracer import export_otlp_json


STAGES = ("Failed search", "Successful retry", "Budget stop")


def _field_names(payload):
    """Match the three synthetic calls by outcome, independent of export order."""
    names = {}
    spans = (
        span
        for resource in payload["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    )
    for span in spans:
        attrs = {item["key"]: item["value"] for item in span["attributes"]}
        code = span["status"]["code"]
        attempt = attrs["agent.retry.attempt"]["intValue"]
        if code == 2 and attrs.get("error.type") == {"stringValue": "budget_exceeded"}:
            stage = "Budget stop"
        elif code == 2 and attempt == "0":
            stage = "Failed search"
        elif code == 1 and attempt == "1":
            stage = "Successful retry"
        else:
            raise ValueError("Unexpected outcome in synthetic trace")
        if stage in names:
            raise ValueError("Duplicate stage in synthetic trace")
        names[stage] = set(attrs)
    if set(names) != set(STAGES):
        raise ValueError("Missing stage in synthetic trace")
    return names


def _experiment(capture_content: bool) -> tuple[dict, dict[str, set[str]]]:
    monitor = ToolCallMonitor(session_budget_usd=0.0002, capture_content=capture_content)
    markers = ("synthetic-session-coral", "synthetic-query-iris", "synthetic-preview-mint")
    for attempt, inputs, status in [(0, 100, "ERROR"), (1, 100, "OK"), (0, 10000, "OK")]:
        try:
            monitor.record_tool_call(
                session_id=markers[0], tool_name="search", model="fast-small",
                input_tokens=inputs, output_tokens=20, duration_ms=10, status=status,
                arguments={"query": markers[1]}, result_preview=markers[2],
                retry_attempt=attempt,
            )
        except BudgetExceededError as exc:
            exception_has_session = markers[0] in str(exc)
            break
    else:
        raise RuntimeError("Expected the third call to exceed the synthetic budget")

    with TemporaryDirectory() as folder:
        path = export_otlp_json("example", monitor.spans, Path(folder) / "trace.json")
        raw = path.read_text(encoding="utf-8")
        payload = json.loads(raw)
        accounting = reconcile(payload)
        keys = _field_names(payload)
    return {
        "marker_occurrences": sum(raw.count(marker) for marker in markers),
        "exception_has_session": exception_has_session,
        "priced_calls": accounting["priced"],
        "budget_stops": accounting["budget_stops"],
        "first_failure_nusd": accounting["cost_nusd"]["first_failure"],
        "successful_retry_nusd": accounting["cost_nusd"]["successful_retry"],
        "known_nusd": accounting["known_nusd"],
    }, keys


def run(capture_content: bool) -> dict:
    return _experiment(capture_content)[0]


def _report(baseline, limited):
    # Only fixed field names and aggregate counts belong in a shareable example.
    def presence(field, keys):
        return "Present" if field in keys else "Omitted"

    def row(label, left, right):
        return f"<tr><th scope='row'>{label}</th><td>{left}</td><td>{right}</td></tr>"

    def table(rows, heading="Field"):
        return (
            f"<table><thead><tr><th>{heading}</th><th>Redacted</th><th>Metadata only</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
        )

    left, left_keys = baseline
    right, right_keys = limited
    calls = []
    for i, name in enumerate(STAGES):
        a, b = left_keys[name], right_keys[name]
        fields = ["session.id", "tool.args", "tool.result_preview", "agent.retry.attempt"]
        if name == "Budget stop":
            fields += ["error.type", "budget.projected_usd"]
        else:
            fields += ["gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.cost_usd"]
        rows = [row(key, presence(key, a), presence(key, b)) for key in fields]
        if name == "Budget stop":
            rows.append(row(
                "Session in exception",
                "Yes" if left["exception_has_session"] else "No",
                "Yes" if right["exception_has_session"] else "No",
            ))
        calls.append(
            f"<details{' open' if i == 0 else ''}><summary><small>0{i + 1}</small>{name}</summary>"
            f"{table(rows)}</details>"
        )
    metrics = [
        ("Priced calls", "priced_calls"),
        ("Failed search", "first_failure_nusd"),
        ("Successful retry", "successful_retry_nusd"),
        ("Budget stops", "budget_stops"),
        ("Total cost", "known_nusd"),
    ]

    def quantity(result, key):
        value = result[key]
        return f"{value:,} nUSD" if key.endswith("_nusd") else str(value)

    totals = [row(label, quantity(left, key), quantity(right, key)) for label, key in metrics]
    template = Path(__file__).with_name("capture_report.html").read_text(encoding="utf-8")
    return Template(template).substitute(
        before=left["marker_occurrences"], after=right["marker_occurrences"],
        calls="".join(calls), totals=table(totals, "Metric"),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, help="Write a new offline report for the synthetic calls.")
    args = parser.parse_args()
    baseline, limited = _experiment(True), _experiment(False)
    if args.html:
        report = _report(baseline, limited)
        try:
            with args.html.open("x", encoding="utf-8") as output:
                output.write(report)
        except OSError as exc:
            parser.error(str(exc))
    print(json.dumps({"redacted": baseline[0], "metadata_only": limited[0]}, indent=2))


if __name__ == "__main__":
    main()
