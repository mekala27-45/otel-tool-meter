"""Cost metering, budget guardrails, retry-loop detection, and latency rollups."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import math
import re
from typing import Any, Dict, List, Optional

from .tracer import ToolSpan, build_redacted_span, new_trace_id, now_ns


DEFAULT_PRICING_PER_1M: Dict[str, tuple[float, float]] = {
    # model: (input_usd_per_1m, output_usd_per_1m)
    "frontier-large": (3.00, 15.00),
    "balanced-mid": (0.80, 3.20),
    "fast-small": (0.15, 0.60),
}


class BudgetExceededError(RuntimeError):
    """Raised when a session exceeds its configured USD cost ceiling."""


def estimate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    pricing: Optional[Dict[str, tuple[float, float]]] = None,
) -> float:
    table = pricing or DEFAULT_PRICING_PER_1M
    in_rate, out_rate = table.get(model, (1.00, 3.00))
    return (max(0, input_tokens) * in_rate + max(0, output_tokens) * out_rate) / 1_000_000.0


def _pct(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(math.ceil((pct / 100.0) * len(ordered))) - 1))
    return round(ordered[idx], 3)


@dataclass
class SessionState:
    trace_id: str
    spent_usd: float = 0.0
    tool_calls: int = 0
    errors: int = 0
    redactions: int = 0
    loop_warnings: int = 0


class ToolCallMonitor:
    """Tracks tool-call spans, redacts payloads, enforces USD budgets, and spots retry loops."""

    def __init__(
        self,
        *,
        session_budget_usd: float = 0.25,
        loop_repeat_threshold: int = 3,
        pricing: Optional[Dict[str, tuple[float, float]]] = None,
        capture_content: bool = True,
    ) -> None:
        if type(capture_content) is not bool:
            raise TypeError("capture_content must be a boolean")
        self._capture_content = capture_content
        self.session_budget_usd = float(session_budget_usd)
        self.loop_repeat_threshold = max(2, int(loop_repeat_threshold))
        self.pricing = pricing or DEFAULT_PRICING_PER_1M
        self.spans: List[ToolSpan] = []
        self._sessions: Dict[str, SessionState] = {}
        self._last_tool: Dict[str, tuple[str, int]] = {}
        self._tool_latencies: Dict[str, List[float]] = defaultdict(list)
        self._tool_costs: Dict[str, float] = defaultdict(float)
        self._tool_counts: Counter[str] = Counter()

    def _get_session(self, session_id: str) -> SessionState:
        state = self._sessions.get(session_id)
        if state is None:
            state = SessionState(trace_id=new_trace_id())
            self._sessions[session_id] = state
        return state

    def record_tool_call(
        self,
        *,
        session_id: str,
        tool_name: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        duration_ms: float,
        status: str = "OK",
        parent_span_id: Optional[str] = None,
        arguments: Optional[Dict[str, Any]] = None,
        result_preview: str = "",
        enforce_budget: bool = True,
        retry_attempt: Optional[int] = None,
    ) -> ToolSpan:
        """Record one call. Use stable tool and model labels in both capture modes."""
        if retry_attempt is not None and (
            type(retry_attempt) is not int or not 0 <= retry_attempt < 2**63
        ):
            raise ValueError("retry_attempt must be a nonnegative int64")
        if not self._capture_content:
            if status not in ("OK", "ERROR"):
                raise ValueError("Expected OK or ERROR without a status description")
            if parent_span_id is not None and (
                not isinstance(parent_span_id, str)
                or not re.fullmatch(r"[0-9a-f]{16}", parent_span_id)
                or parent_span_id == "0" * 16
            ):
                raise ValueError("Expected a nonzero 16-digit lowercase hex parent span ID")

        state = self._get_session(session_id)
        cost = estimate_cost_usd(model, input_tokens, output_tokens, self.pricing)
        projected = state.spent_usd + cost

        attrs: Dict[str, Any] = {
            "gen_ai.tool.name": tool_name,
            "gen_ai.request.model": model,
        }
        if self._capture_content:
            attrs["session.id"] = session_id
        if retry_attempt is not None:
            attrs["agent.retry.attempt"] = retry_attempt

        if enforce_budget and projected > self.session_budget_usd:
            err_span = build_redacted_span(
                name=f"tool.{tool_name}",
                trace_id=state.trace_id,
                parent_span_id=parent_span_id,
                start_time_ns=now_ns(),
                end_time_ns=now_ns(),
                status="ERROR",
                attributes={
                    **attrs,
                    "error.type": "budget_exceeded",
                    "budget.limit_usd": self.session_budget_usd,
                    "budget.projected_usd": round(projected, 6),
                },
            )
            self.spans.append(err_span)
            state.errors += 1
            label = f"Session {session_id}" if self._capture_content else "Session"
            raise BudgetExceededError(
                f"{label} projected spend ${projected:.6f} exceeds ${self.session_budget_usd:.6f}"
            )

        # Consecutive identical tool loop detection.
        prev_tool, streak = self._last_tool.get(session_id, ("", 0))
        if prev_tool == tool_name:
            streak += 1
        else:
            streak = 1
        self._last_tool[session_id] = (tool_name, streak)
        loop_flag = streak >= self.loop_repeat_threshold
        if loop_flag:
            state.loop_warnings += 1

        end_ns = now_ns()
        start_ns = end_ns - int(max(0.0, duration_ms) * 1_000_000)
        attrs.update({
            "gen_ai.usage.input_tokens": input_tokens,
            "gen_ai.usage.output_tokens": output_tokens,
            "gen_ai.cost_usd": round(cost, 6),
            "tool.status": status,
            "tool.loop_warning": loop_flag,
        })
        if self._capture_content:
            attrs["tool.args"] = arguments or {}
            attrs["tool.result_preview"] = result_preview
        span = build_redacted_span(
            name=f"tool.{tool_name}",
            trace_id=state.trace_id,
            parent_span_id=parent_span_id,
            start_time_ns=start_ns,
            end_time_ns=end_ns,
            status=status,
            attributes=attrs,
        )
        self.spans.append(span)

        state.spent_usd = projected
        state.tool_calls += 1
        if status != "OK":
            state.errors += 1
        state.redactions += span.redactions
        self._tool_latencies[tool_name].append(duration_ms)
        self._tool_costs[tool_name] += cost
        self._tool_counts[tool_name] += 1
        return span

    def summary(self) -> Dict[str, Any]:
        total_cost = sum(s.spent_usd for s in self._sessions.values())
        total_redactions = sum(s.redactions for s in self._sessions.values())
        total_errors = sum(s.errors for s in self._sessions.values())
        total_loops = sum(s.loop_warnings for s in self._sessions.values())
        by_tool = {}
        for tool, count in sorted(self._tool_counts.items()):
            lats = self._tool_latencies[tool]
            by_tool[tool] = {
                "calls": count,
                "cost_usd": round(self._tool_costs[tool], 6),
                "p50_ms": _pct(lats, 50),
                "p95_ms": _pct(lats, 95),
            }
        return {
            "sessions": len(self._sessions),
            "total_spans": len(self.spans),
            "total_cost_usd": round(total_cost, 6),
            "total_redactions": total_redactions,
            "total_errors": total_errors,
            "loop_warnings": total_loops,
            "by_tool": by_tool,
        }
