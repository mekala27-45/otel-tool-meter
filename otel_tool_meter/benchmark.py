"""Deterministic synthetic benchmark for redaction, cost metering, loops, and OTLP export."""

from __future__ import annotations

import json
import random
import tempfile
import time
from pathlib import Path

from .monitor import BudgetExceededError, ToolCallMonitor
from .tracer import export_otlp_json


def run_benchmark(n_calls: int = 1000, seed: int = 20261221) -> dict:
    rng = random.Random(seed)
    monitor = ToolCallMonitor(session_budget_usd=0.50, loop_repeat_threshold=3)
    tools = ["sql_query", "web_fetch", "file_read", "code_exec"]
    models = ["fast-small", "balanced-mid", "frontier-large"]

    t0 = time.perf_counter()
    budget_stops = 0
    for i in range(n_calls):
        session_id = f"sess-{i % 10}"
        # Force one repeating loop every ~40 calls.
        tool = "web_fetch" if (40 <= i % 100 <= 43) else rng.choice(tools)
        model = rng.choice(models)
        args = {"query": f"SELECT count(*) FROM events WHERE day = {i % 30}"}
        if i % 5 == 0:
            args["Authorization"] = "Bearer secret_token_1234567890abcdef"
            args["email"] = "user@example.com"
        preview = "ok"
        if i % 7 == 0:
            preview = "key=AKIAIOSFODNN7EXAMPLE card=4111-1111-1111-1111"
        try:
            monitor.record_tool_call(
                session_id=session_id,
                tool_name=tool,
                model=model,
                input_tokens=rng.randint(250, 2200),
                output_tokens=rng.randint(80, 700),
                duration_ms=round(rng.uniform(15.0, 480.0), 2),
                status="OK" if rng.random() > 0.04 else "ERROR",
                arguments=args,
                result_preview=preview,
            )
        except BudgetExceededError:
            budget_stops += 1

    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "otlp_spans.json"
        export_otlp_json("agent-worker", monitor.spans, out_path)
        otlp_bytes = out_path.stat().st_size
        raw_exported = out_path.read_text(encoding="utf-8")

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    leaked = any(
        s in raw_exported
        for s in ("AKIAIOSFODNN7EXAMPLE", "4111-1111-1111-1111", "secret_token_1234567890abcdef", "user@example.com")
    )
    summary = monitor.summary()
    summary.update(
        {
            "attempted_calls": n_calls,
            "budget_stops": budget_stops,
            "secrets_leaked_in_export": leaked,
            "otlp_export_bytes": otlp_bytes,
            "elapsed_ms": round(elapsed_ms, 2),
            "throughput_spans_per_sec": round(len(monitor.spans) / (elapsed_ms / 1000.0), 1),
        }
    )
    return summary


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), indent=2))
