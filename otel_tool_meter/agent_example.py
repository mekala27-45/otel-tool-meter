"""Replay the synthetic coordinator and specialist example from OTel GenAI PR #909."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .reconcile import reconcile
from .tracer import ToolSpan, export_otlp_json


def example_spans():
    # Each agent reports its own calls. The specialist's call belongs to it alone.
    rows = [
        ("invoke_agent", 150, None),
        ("chat", 70, 1),
        ("invoke_agent", 50, 1),
        ("chat", 50, 3),
        ("chat", 80, 1),
    ]
    return [
        ToolSpan(
            name=operation, trace_id="a" * 32, span_id=f"{index:016x}",
            parent_span_id=f"{parent:016x}" if parent else None,
            start_time_ns=index, end_time_ns=11 - index, status="OK",
            attributes={
                "gen_ai.operation.name": operation,
                "gen_ai.request.model": "fast-small",
                "gen_ai.usage.input_tokens": inputs,
                "gen_ai.usage.output_tokens": 0,
            },
        )
        for index, (operation, inputs, parent) in enumerate(rows, start=1)
    ]


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        path = export_otlp_json("agent-demo", example_spans(), Path(folder) / "trace.json")
        batch = json.loads(path.read_text(encoding="utf-8"))
    print(json.dumps({
        "all_usage": reconcile(batch),
        "inference_only": reconcile(batch, inference_only=True),
    }, indent=2))
