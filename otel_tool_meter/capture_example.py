"""Check what leaves the process for the same three synthetic tool calls."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .monitor import BudgetExceededError, ToolCallMonitor
from .reconcile import reconcile
from .tracer import export_otlp_json


def run(capture_content: bool) -> dict:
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
        accounting = reconcile(json.loads(raw))
    return {
        "marker_occurrences": sum(raw.count(marker) for marker in markers),
        "exception_has_session": exception_has_session,
        "priced_calls": accounting["priced"],
        "budget_stops": accounting["budget_stops"],
        "first_failure_nusd": accounting["cost_nusd"]["first_failure"],
        "successful_retry_nusd": accounting["cost_nusd"]["successful_retry"],
        "known_nusd": accounting["known_nusd"],
    }


if __name__ == "__main__":
    print(json.dumps({"redacted": run(True), "metadata_only": run(False)}, indent=2))
