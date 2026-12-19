"""Build two small OTLP batches with one repeated row and one conflicting span."""

from copy import deepcopy
import json
from pathlib import Path

from .monitor import BudgetExceededError, ToolCallMonitor
from .tracer import export_otlp_json


def write_example(folder: Path):
    monitor = ToolCallMonitor(session_budget_usd=0.001)

    def call(model, inputs, outputs, attempt, status):
        span = monitor.record_tool_call(
            session_id="demo", tool_name="search", model=model,
            input_tokens=inputs, output_tokens=outputs, duration_ms=12, status=status,
        )
        span.attributes["agent.retry.attempt"] = attempt
        return span

    call("fast-small", 100, 20, 0, "ERROR")
    call("balanced-mid", 50, 10, 1, "ERROR")
    call("balanced-mid", 50, 25, 2, "OK")
    original = call("frontier-large", 10, 5, 0, "OK")
    try:
        call("frontier-large", 1000, 500, 0, "OK")
    except BudgetExceededError:
        pass

    correction = deepcopy(original)
    correction.attributes["gen_ai.usage.input_tokens"] = 99
    correction.attributes["gen_ai.cost_usd"] = 0.000372
    batches = [monitor.spans, [deepcopy(original), correction]]
    paths = []
    for i, batch in enumerate(batches, start=1):
        path = export_otlp_json("demo", batch, folder / f"batch-{i}.json")
        paths.append(path)
    return paths


if __name__ == "__main__":
    from tempfile import TemporaryDirectory

    from .reconcile import reconcile

    with TemporaryDirectory() as directory:
        paths = write_example(Path(directory))
        batches = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
        print(json.dumps(reconcile(*batches), indent=2, sort_keys=True))
