"""Reconcile repeated OTLP JSON exports without relying on arrival order."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import re

from .monitor import DEFAULT_PRICING_PER_1M

MODEL = "gen_ai.request.model"
INPUT = "gen_ai.usage.input_tokens"
OUTPUT = "gen_ai.usage.output_tokens"
ATTEMPT = "agent.retry.attempt"
ERROR = "error.type"
OPERATION = "gen_ai.operation.name"
INFERENCE = {"chat", "generate_content", "text_completion", "realtime_inference"}
FIELDS = {MODEL, INPUT, OUTPUT, ATTEMPT, ERROR}
OUTCOMES = ("ordinary", "first_failure", "failed_retry", "successful_retry", "unset")
REASONS = ("conflict", "invalid_fields", "missing_usage", "missing_model", "unpriced")


@dataclass(frozen=True)
class Observation:
    model: str | None
    inputs: int | None
    outputs: int | None
    attempt: int
    status: int
    blocked: bool
    operation: str | None = None


def _number(value):
    if not isinstance(value, dict) or set(value) != {"intValue"}:
        raise ValueError
    raw = value["intValue"]
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,19}", raw):
        raw = int(raw)
    if type(raw) is not int or not 0 <= raw < 2**63:
        raise ValueError
    return raw


def _string(value):
    if not isinstance(value, dict) or set(value) != {"stringValue"}:
        raise ValueError
    raw = value["stringValue"]
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError
    return raw


def _observe(span, inference_only):
    fields = {}
    attrs = span.get("attributes", [])
    if not isinstance(attrs, list):
        raise ValueError
    for attr in attrs:
        if not isinstance(attr, dict) or not isinstance(attr.get("key"), str):
            raise ValueError
        key = attr["key"]
        if key in FIELDS or (inference_only and key == OPERATION):
            if key in fields:
                raise ValueError
            fields[key] = attr.get("value")

    operation = _string(fields[OPERATION]) if OPERATION in fields else None
    if operation and operation != operation.strip():
        raise ValueError
    if operation not in INFERENCE and not {MODEL, INPUT, OUTPUT}.intersection(fields):
        return None
    status = span.get("status", {})
    if not isinstance(status, dict):
        raise ValueError
    code = status.get("code", 0)
    if type(code) is not int or code not in (0, 1, 2):
        raise ValueError
    return Observation(
        _string(fields[MODEL]) if MODEL in fields else None,
        _number(fields[INPUT]) if INPUT in fields else None,
        _number(fields[OUTPUT]) if OUTPUT in fields else None,
        _number(fields[ATTEMPT]) if ATTEMPT in fields else 0,
        code,
        code == 2 and fields.get(ERROR) == {"stringValue": "budget_exceeded"}
        and INPUT not in fields and OUTPUT not in fields,
        operation,
    )


def _rows(parent, key):
    if not isinstance(parent, dict) or not isinstance(parent.get(key), list):
        raise ValueError("Expected an array named " + key)
    yield from parent[key]


def _identity(span):
    if not isinstance(span, dict):
        return None
    trace, sid = span.get("traceId"), span.get("spanId")
    for raw, size in ((trace, 32), (sid, 16)):
        if (not isinstance(raw, str) or len(raw) != size
                or not re.fullmatch("[0-9a-fA-F]+", raw) or int(raw, 16) == 0):
            return None
    return trace.lower(), sid.lower()


def _outcome(record):
    if record.status == 0:
        return "unset"
    if record.status == 2:
        return "failed_retry" if record.attempt else "first_failure"
    return "successful_retry" if record.attempt else "ordinary"


def _rates():
    # USD per million tokens -> billionths of a dollar per token.
    for model, rates in DEFAULT_PRICING_PER_1M.items():
        converted = [Decimal(str(rate)) * 1000 for rate in rates]
        if any(rate < 0 or rate != int(rate) for rate in converted):
            raise ValueError("Rates must be whole, nonnegative nano-USD per token")
        yield model, tuple(map(int, converted))


def reconcile(*exports: dict, inference_only: bool = False) -> dict:
    """Group by identity, quarantine conflicts, then price unambiguous usage."""
    variants = defaultdict(set)
    counts = Counter(observations=0, invalid_ids=0, duplicates=0,
                     unrelated=0, budget_stops=0, priced=0)
    costs = dict.fromkeys(OUTCOMES, 0)
    excluded = dict.fromkeys(REASONS, 0)
    if inference_only:
        counts.update(outside_inference=0, priced_input_tokens=0, priced_output_tokens=0)
        excluded["missing_operation"] = 0
    rates = dict(_rates())

    for payload in exports:
        for resource in _rows(payload, "resourceSpans"):
            for scope in _rows(resource, "scopeSpans"):
                for span in _rows(scope, "spans"):
                    counts["observations"] += 1
                    key = _identity(span)
                    if key is None:
                        counts["invalid_ids"] += 1
                        continue
                    try:
                        record = _observe(span, inference_only)
                    except ValueError:
                        record = "invalid"
                    if record in variants[key]:
                        counts["duplicates"] += 1
                    variants[key].add(record)

    # Filter after grouping so an operation change cannot hide a conflicting export.
    for bucket in variants.values():
        if len(bucket) > 1:
            excluded["conflict"] += 1
            continue
        obs = next(iter(bucket))
        if obs is None:
            counts["unrelated"] += 1
        elif obs == "invalid":
            excluded["invalid_fields"] += 1
        elif obs.blocked:
            counts["budget_stops"] += 1
        elif inference_only and obs.operation is None:
            excluded["missing_operation"] += 1
        elif inference_only and obs.operation not in INFERENCE:
            counts["outside_inference"] += 1
        elif obs.inputs is None or obs.outputs is None:
            excluded["missing_usage"] += 1
        elif obs.model is None:
            excluded["missing_model"] += 1
        elif obs.model not in rates:
            excluded["unpriced"] += 1
        else:
            counts["priced"] += 1
            if inference_only:
                counts["priced_input_tokens"] += obs.inputs
                counts["priced_output_tokens"] += obs.outputs
            in_rate, out_rate = rates[obs.model]
            costs[_outcome(obs)] += obs.inputs * in_rate + obs.outputs * out_rate

    return {**counts, "excluded": excluded, "cost_nusd": costs,
            "known_nusd": sum(costs.values()),
            "incomplete": bool(counts["invalid_ids"] or any(excluded.values()))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--strict", action="store_true",
                        help="Exit 1 if any costs are unresolved")
    parser.add_argument("--inference-only", action="store_true",
                        help="Price named GenAI inference operations from one reporting layer")
    args = parser.parse_args()
    try:
        exports = (json.loads(p.read_text(encoding="utf-8")) for p in args.files)
        report = reconcile(*exports, inference_only=args.inference_only)
    except (OSError, ValueError, RecursionError):
        parser.error("Cannot read OTLP JSON. Check file access and the export structure.")
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(args.strict and report["incomplete"])


if __name__ == "__main__":
    raise SystemExit(main())
