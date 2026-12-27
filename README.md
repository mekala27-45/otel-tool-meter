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

## Count model calls once in an agent trace

An agent can report the same tokens as its child model calls. These spans have different IDs, so deduplicating by ID still charges twice. Use one reporting layer and select inference operations when the trace includes agent summaries.

```bash
python -m otel_tool_meter.agent_example
python -m otel_tool_meter.reconcile --inference-only --strict trace.json
```

The first command recreates the [OpenTelemetry GenAI example by abhs50](https://github.com/open-telemetry/semantic-conventions-genai/pull/909) with synthetic IDs, the local `fast-small` rate and zero output tokens. The second reads your own OTLP JSON.

| Selection | Priced spans | Input tokens | Synthetic cost (nUSD) |
| --- | ---: | ---: | ---: |
| All usage, including two agent summaries | 5 | 400 | 60,000 |
| Inference only | 3 | 200 | 30,000 |

The three calls consume 70, 50 and 80 tokens. The coordinator reports 150 and the specialist reports 50. Those summaries describe the same work.

`--inference-only` prices `chat`, `generate_content`, `text_completion` and `realtime_inference` in `gen_ai.operation.name`. Other named operations with accounting fields, including `invoke_agent` and `fetch_response`, count as `outside_inference`. The token subtotals cover priced calls only. Missing operation names on usage records, malformed attributes and conflicting operations for one span remain unresolved. Budget stops stay separate.

Use the default mode for this project's untyped tool exports. If both a gateway and an application record the same inference under different IDs, select one service before exporting. The filter cannot identify that overlap or reconstruct sampled-out calls.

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
