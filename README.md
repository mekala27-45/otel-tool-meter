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
