"""W3C trace context, OpenTelemetry-compatible span model, and OTLP JSON exporter."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import secrets
import time
from typing import Any, Dict, List, Optional

from .redactor import redact_value


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def format_traceparent(trace_id: str, span_id: str, sampled: bool = True) -> str:
    flags = "01" if sampled else "00"
    return f"00-{trace_id}-{span_id}-{flags}"


def parse_traceparent(header: str) -> tuple[str, str, bool]:
    parts = header.strip().split("-")
    if len(parts) != 4 or parts[0] != "00":
        raise ValueError("Invalid W3C traceparent header.")
    trace_id, span_id, flags = parts[1], parts[2], parts[3]
    if len(trace_id) != 32 or len(span_id) != 16:
        raise ValueError("Invalid trace_id or span_id length.")
    return trace_id, span_id, (int(flags, 16) & 1) == 1


@dataclass
class ToolSpan:
    name: str
    trace_id: str
    span_id: str
    parent_span_id: Optional[str]
    start_time_ns: int
    end_time_ns: int
    status: str  # "OK" | "ERROR"
    attributes: Dict[str, Any] = field(default_factory=dict)
    redactions: int = 0

    @property
    def duration_ms(self) -> float:
        return round((self.end_time_ns - self.start_time_ns) / 1_000_000.0, 3)

    def to_otlp_dict(self) -> Dict[str, Any]:
        attrs = []
        for k, v in self.attributes.items():
            if isinstance(v, bool):
                val = {"boolValue": v}
            elif isinstance(v, int):
                val = {"intValue": str(v)}
            elif isinstance(v, float):
                val = {"doubleValue": v}
            else:
                val = {"stringValue": str(v)}
            attrs.append({"key": k, "value": val})
        return {
            "traceId": self.trace_id,
            "spanId": self.span_id,
            "parentSpanId": self.parent_span_id or "",
            "name": self.name,
            "startTimeUnixNano": str(self.start_time_ns),
            "endTimeUnixNano": str(self.end_time_ns),
            "status": {"code": 1 if self.status == "OK" else 2},
            "attributes": attrs,
        }


def build_redacted_span(
    *,
    name: str,
    trace_id: str,
    parent_span_id: Optional[str],
    start_time_ns: int,
    end_time_ns: int,
    status: str,
    attributes: Dict[str, Any],
) -> ToolSpan:
    clean_attrs, redactions = redact_value(attributes)
    return ToolSpan(
        name=name,
        trace_id=trace_id,
        span_id=new_span_id(),
        parent_span_id=parent_span_id,
        start_time_ns=start_time_ns,
        end_time_ns=end_time_ns,
        status=status,
        attributes=clean_attrs,
        redactions=redactions,
    )


def export_otlp_json(
    service_name: str, spans: List[ToolSpan], output_path: str | Path
) -> Path:
    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": service_name}}
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "otel-tool-meter", "version": "0.1.0"},
                        "spans": [s.to_otlp_dict() for s in spans],
                    }
                ],
            }
        ]
    }
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def now_ns() -> int:
    return time.time_ns()


def span_as_dict(span: ToolSpan) -> Dict[str, Any]:
    return asdict(span)
