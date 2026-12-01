"""Confidence guardrails: a similarity gate plus an LLM groundedness verifier."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from ..config import Settings
from ..llm import LLMClient, LLMError
from ..observability import Trace
from ..session import SessionState
from ..tools.registry import TurnContext

VERIFIER_PROMPT = """You audit replies written by a customer-support agent for Lumen Fiber, an internet provider.
Compare the REPLY with the EVIDENCE (policy excerpts and tool results from this conversation).

Return only JSON: {"verdict": "...", "unsupported_claims": ["..."], "confidence": 0.0-1.0}

verdict is exactly one of:
- "grounded": every factual claim about policies, prices, limits, timelines, account data, or actions taken is supported by EVIDENCE.
- "conversational": the reply makes no such factual claims (greeting, asking for details or confirmation,
  declining an off-topic request, saying it will check something or connect the customer with a specialist).
  A question to the customer is not a claim, even if it mentions an amount the customer asked for.
- "ungrounded": at least one such claim is missing from or contradicts EVIDENCE.
- "off_topic": the reply helps with something unrelated to internet service, billing, or the customer's account.

confidence is how sure you are of the verdict."""

Action = Literal["pass", "escalate", "replace", "unverified"]


@dataclass
class GuardDecision:
    action: Action
    verdict: str
    reason: str
    confidence: float | None = None
    top_score: float | None = None
    threshold: float | None = None
    sources: list[dict[str, Any]] = field(default_factory=list)
    unsupported_claims: list[str] = field(default_factory=list)

    def to_event(self) -> dict[str, Any]:
        return asdict(self)


def collect_sources(turn: TurnContext) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for r in turn.retrievals:
        for c in r["chunks"]:
            if c["score"] >= r["threshold"] and c["id"] not in seen:
                seen[c["id"]] = {"id": c["id"], "title": c["title"], "section": c["section"], "score": round(c["score"], 3)}
    return sorted(seen.values(), key=lambda s: -s["score"])[:5]


def collect_evidence(session: SessionState, window: int = 24, limit: int = 9000) -> str:
    """Tool outputs from recent history, so multi-turn answers are checked against earlier lookups too."""
    blocks = [m["content"] for m in session.messages[-window:] if m.get("role") == "tool"]
    text = "\n---\n".join(blocks)
    if session.customer:
        text = f"verified customer: {json.dumps(session.customer)}\n---\n{text}"
    return text[-limit:]


async def evaluate_answer(
    *, session: SessionState, user_text: str, answer: str, turn: TurnContext,
    llm: LLMClient, trace: Trace, settings: Settings,
) -> GuardDecision:
    sources = collect_sources(turn)
    top = max((r["top_score"] for r in turn.retrievals), default=None)
    base = {"top_score": top, "threshold": settings.similarity_threshold, "sources": sources}

    if turn.ticket:
        return GuardDecision("pass", "escalated", "The agent handed off to a specialist.", **base)
    if not answer:
        return GuardDecision("escalate", "empty_answer", "The model produced no answer.", **base)

    # Gate 1: retrieval confidence. If every lookup this turn was weak, don't trust the answer.
    if turn.retrievals and not any(r["confident"] for r in turn.retrievals):
        return GuardDecision(
            "escalate", "low_retrieval_confidence",
            f"Best policy match scored {top:.2f}, below the {settings.similarity_threshold:.2f} threshold.", **base,
        )

    # Gate 2: secondary verification of every factual claim against the evidence.
    try:
        with trace.span("guard.verify", "guard"):
            result = await llm.json(
                messages=[
                    {"role": "system", "content": VERIFIER_PROMPT},
                    {"role": "user", "content": f"CUSTOMER MESSAGE:\n{user_text}\n\n"
                                                f"EVIDENCE:\n{collect_evidence(session) or '(none)'}\n\nREPLY:\n{answer}"},
                ],
                trace=trace, purpose="groundedness check",
            )
    except LLMError:
        if settings.strict_grounding:
            return GuardDecision("escalate", "verifier_unavailable", "The answer couldn't be verified.", **base)
        return GuardDecision("unverified", "verifier_unavailable", "The answer couldn't be verified.", **base)

    verdict = str(result.get("verdict", "ungrounded"))
    try:
        confidence = max(0.0, min(1.0, float(result.get("confidence", 0))))
    except (TypeError, ValueError):
        confidence = 0.0
    claims = [str(c) for c in result.get("unsupported_claims", []) if c][:5]

    if verdict == "off_topic":
        return GuardDecision("replace", verdict, "The reply went outside support scope.", confidence, **base)
    if verdict == "conversational":
        return GuardDecision("pass", verdict, "No factual claims to check.", confidence, **base)
    if verdict == "grounded" and confidence >= settings.verifier_min_confidence:
        return GuardDecision("pass", verdict, "All claims are supported by sources.", confidence, **base)
    return GuardDecision(
        "escalate", "ungrounded",
        "The reply contained claims the sources don't support." if claims else
        f"Verifier confidence {confidence:.2f} is below {settings.verifier_min_confidence:.2f}.",
        confidence, unsupported_claims=claims, **base,
    )
