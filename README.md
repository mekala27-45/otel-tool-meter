# otel-tool-meter

OpenTelemetry-compatible tracer, per-session USD cost meter, budget guardrail, retry-loop detector, and recursive PII/secret redactor for AI agent tool calls. Zero external dependencies.

## What it provides

- **W3C Trace Context and OTLP JSON export**: Generates `trace_id`/`span_id`, parses and formats `traceparent` headers, and writes standard `resourceSpans` OTLP JSON files.
- **Recursive attribute redaction**: Scrubs sensitive key names (`authorization`, `api_key`, `password`, `token`, `secret`), AWS/GitHub/OpenAI keys, Bearer tokens, emails, and Luhn-valid payment card numbers before spans are stored or exported.
- **Cost metering and budget stops**: Tracks per-model token spend and raises `BudgetExceededError` (while recording an error span) before exceeding a session USD cap.
- **Loop and latency visibility**: Flags consecutive identical tool-call streaks and computes p50/p95 latency and cost rollups per tool.

## Quick start

Run unit tests:

```bash
python3 -m unittest discover -s tests -v
```

Run the synthetic multi-agent trace and cost benchmark:

```bash
python3 -m otel_tool_meter.benchmark
```

## Trace a retry without keeping the conversation

A support agent can put a customer's entire request in a search query or error preview. Pattern redaction catches recognizable secrets. It can still leave ordinary sentences intact. Use `capture_content=False` when only operational data belongs in the trace.

```python
from otel_tool_meter.monitor import ToolCallMonitor

monitor = ToolCallMonitor(capture_content=False)
span = monitor.record_tool_call(
    session_id="case-01", tool_name="search", model="fast-small",
    input_tokens=100, output_tokens=20, duration_ms=10,
    arguments={"query": "Which delivery is delayed?"},
    result_preview="Delivery moved to Friday", retry_attempt=1,
)
assert "tool.args" not in span.attributes
```

Replay a synthetic search failure, a successful retry and a budget stop through both modes.

```bash
python -m otel_tool_meter.capture_example --html comparison.html
```

Open `comparison.html` offline. Expand **Budget stop** to see where the session ID appears in the default trace and exception. The report shows selected field names, presence and costs. It never copies argument or result values. The command requires a new filename and still prints JSON. Omit `--html comparison.html` for JSON alone.

| Observed in the example | Redacted (default) | Metadata only |
| --- | ---: | ---: |
| Occurrences of three synthetic text markers in OTLP | 7 | 0 |
| Session label in the budget exception | Yes | No |
| Priced calls / budget stops | 2 / 1 | 2 / 1 |
| Failure / successful retry (nUSD) | 27,000 / 27,000 | 27,000 / 27,000 |

Metadata-only mode omits arguments, previews and session IDs before storing spans. It keeps trace IDs for grouping. Session keys still exist in the monitor's memory for budgets and loop detection. Use stable, non-sensitive tool, model and service labels. Those labels remain visible. Supply `OK` or `ERROR` for status and a valid lowercase span ID for a parent. Adding attributes manually after recording bypasses these controls.

Compatibility keeps the original redacted mode on by default. This is a local capture option. See [OpenTelemetry's GenAI content guidance](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/README.md) for the broader opt-in convention.

## Reconcile overlapping exports

A collector sends the same span twice. A later batch reports a different token count for it. Which number should go in the cost report?

```bash
python -m otel_tool_meter.reconcile_example
python -m otel_tool_meter.reconcile --strict batch-1.json batch-2.json
```

The first command generates both batches in a temporary directory. The second takes your own [OTLP JSON](https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding) files. Reports contain aggregate counts and integer billionths of a dollar (nUSD). No raw attributes or identifiers appear in the report.

| Example record | Cost counted (nUSD) |
| --- | ---: |
| Initial failure | 27,000 |
| Failed retry | 72,000 |
| Successful retry | 120,000 |
| Original, repeat and conflicting correction | Excluded |
| Budget stop before usage | No call |
| **Known subtotal** | **219,000** |

Summing the exported charge fields gives 801,000 nUSD. The extra 582,000 belongs to three rows for one disputed span. There is no way to tell which version is correct from these batches alone. The report sets `incomplete` to true. With `--strict`, the command exits 1 for unresolved rows, 2 for a bad file or envelope and 0 for a complete report.

The reconciler groups by trace and span ID across all input files. It compares normalized model, usage, attempt, status and budget-stop fields before pricing. Attribute order and unrelated metadata do not affect the result. Repeated variants count as duplicates even inside a conflict. Malformed accounting fields share one invalid variant per identity. A conflicting variant excludes the entire identity, regardless of arrival order.

The synthetic rate card comes from `monitor.py`. Unknown models stay unpriced. Both input and output usage are required. The optional local attribute `agent.retry.attempt` starts at zero. Without it, calls count as initial attempts. Status UNSET has its own bucket. An explicit successful retry says nothing about the outcome of the whole workflow. This in-memory check does not price cache discounts, infer retries, or reconcile invoices.

## Measured synthetic benchmark

Executed on Python 3 inside Linux sandbox (`python3 -m otel_tool_meter.benchmark`, `1,000` attempted tool calls across `10` sessions):

| Metric | Value |
| --- | --- |
| Total spans emitted | `1,000` |
| Redactions applied | `686` |
| Secrets leaked in OTLP export | `false` |
| Total metered spend | `$4.124042` |
| Session budget stops triggered | `1` |
| Consecutive loop warnings | `77` |
| OTLP JSON export size | `2,245,420 bytes` |
| Elapsed time | `140.49 ms` |
| Throughput | `7,118.1 spans/s` |

All benchmark workloads are synthetic and generated deterministically in `otel_tool_meter/benchmark.py`.

## Repository layout

- `otel_tool_meter/redactor.py` — recursive secret, PII, and Luhn PAN redactor
- `otel_tool_meter/tracer.py` — W3C `traceparent` helpers, `ToolSpan`, and OTLP JSON exporter
- `otel_tool_meter/monitor.py` — cost estimator, `BudgetExceededError`, retry-loop detector, latency rollups
- `otel_tool_meter/benchmark.py` — synthetic multi-agent trace and export benchmark
- `tests/test_otel_tool_meter.py` — unit and integration tests
- `.github/workflows/ci.yml` — automated CI tests and benchmark
- `Dockerfile` — minimal Python 3.12 container

## License

MIT
