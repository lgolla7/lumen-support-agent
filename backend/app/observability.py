"""Per-request traces: spans, LLM calls, token usage and estimated cost."""
from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Iterator

# USD per 1M tokens. Placeholder list prices: verify against current OpenAI pricing.
PRICES: dict[str, dict[str, float]] = {
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
    "gpt-4.1-mini": {"input": 0.40, "output": 1.60},
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "text-embedding-3-small": {"input": 0.02, "output": 0.0},
}
REALTIME_PRICES: dict[str, dict[str, float]] = {
    "gpt-realtime": {"text_in": 4.0, "text_out": 16.0, "audio_in": 32.0, "audio_out": 64.0, "cached_in": 0.4},
}


def _lookup(table: dict[str, dict[str, float]], model: str) -> dict[str, float] | None:
    # Longest-prefix match so "gpt-4o-mini-2024-07-18" resolves to "gpt-4o-mini".
    for key in sorted(table, key=len, reverse=True):
        if model.startswith(key):
            return table[key]
    return None


def llm_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    price = _lookup(PRICES, model)
    if price is None:
        return 0.0
    return (prompt_tokens * price["input"] + completion_tokens * price["output"]) / 1_000_000


def realtime_cost(model: str, usage: dict[str, Any]) -> float:
    price = _lookup(REALTIME_PRICES, model)
    if price is None:
        return 0.0
    inp = usage.get("input_token_details") or {}
    out = usage.get("output_token_details") or {}
    cached = inp.get("cached_tokens", 0) or 0
    text_in = max((inp.get("text_tokens", 0) or 0) - cached, 0)
    return (
        text_in * price["text_in"]
        + cached * price["cached_in"]
        + (inp.get("audio_tokens", 0) or 0) * price["audio_in"]
        + (out.get("text_tokens", 0) or 0) * price["text_out"]
        + (out.get("audio_tokens", 0) or 0) * price["audio_out"]
    ) / 1_000_000


@dataclass
class Span:
    name: str
    kind: str
    start: float
    end: float | None = None
    status: str = "ok"
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMCall:
    model: str
    purpose: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    latency_ms: float
    ttft_ms: float | None
    prompt_preview: str
    output_preview: str


class Trace:
    def __init__(self, session_id: str, mode: str, label: str = "") -> None:
        self.id = uuid.uuid4().hex[:12]
        self.session_id = session_id
        self.mode = mode
        self.label = label
        self.started_at = datetime.now(timezone.utc)
        self._t0 = time.perf_counter()
        self._t_end: float | None = None
        self.spans: list[Span] = []
        self.llm_calls: list[LLMCall] = []
        self.first_token_at: float | None = None

    @contextmanager
    def span(self, name: str, kind: str, **meta: Any) -> Iterator[Span]:
        span = Span(name=name, kind=kind, start=time.perf_counter(), meta=meta)
        self.spans.append(span)
        try:
            yield span
        except BaseException:
            span.status = "error"
            raise
        finally:
            span.end = time.perf_counter()

    def mark_first_token(self) -> None:
        if self.first_token_at is None:
            self.first_token_at = time.perf_counter()

    def record_llm(self, call: LLMCall) -> None:
        self.llm_calls.append(call)

    def finish(self) -> None:
        self._t_end = time.perf_counter()

    @property
    def total_cost(self) -> float:
        return sum(c.cost_usd for c in self.llm_calls)

    @property
    def total_tokens(self) -> int:
        return sum(c.prompt_tokens + c.completion_tokens for c in self.llm_calls)

    def _ms(self, t: float) -> float:
        return round((t - self._t0) * 1000, 1)

    def to_dict(self) -> dict[str, Any]:
        end = self._t_end or time.perf_counter()
        return {
            "id": self.id,
            "mode": self.mode,
            "label": self.label,
            "started_at": self.started_at.isoformat(),
            "total_ms": self._ms(end),
            "ttft_ms": self._ms(self.first_token_at) if self.first_token_at else None,
            "spans": [
                {
                    "name": s.name,
                    "kind": s.kind,
                    "start_ms": self._ms(s.start),
                    "duration_ms": round(((s.end or end) - s.start) * 1000, 1),
                    "status": s.status,
                    "meta": s.meta,
                }
                for s in self.spans
            ],
            "llm_calls": [c.__dict__ for c in self.llm_calls],
            "totals": {
                "prompt_tokens": sum(c.prompt_tokens for c in self.llm_calls),
                "completion_tokens": sum(c.completion_tokens for c in self.llm_calls),
                "cost_usd": round(self.total_cost, 6),
            },
        }


class CostLedger:
    """Process-wide daily spend guard so a public demo can't be drained."""

    def __init__(self) -> None:
        self._day = date.today()
        self._spent = 0.0

    def _roll(self) -> None:
        if date.today() != self._day:
            self._day, self._spent = date.today(), 0.0

    def add(self, usd: float) -> None:
        self._roll()
        self._spent += usd

    def over_cap(self, cap: float) -> bool:
        self._roll()
        return self._spent >= cap


ledger = CostLedger()
