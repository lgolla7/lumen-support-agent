"""Deterministic refund rules. The LLM proposes; this code decides.

Must stay in sync with data/policies/refund-policy.md.
"""
from __future__ import annotations

from dataclasses import dataclass

# tier -> (per-request limit, annual limit) in USD
REFUND_LIMITS: dict[str, tuple[float, float]] = {
    "basic": (50.0, 100.0),
    "plus": (150.0, 300.0),
    "business": (500.0, 2000.0),
}
GOODWILL_CAP = 25.0

# Escalation response targets by tier (escalation.md)
RESPONSE_TARGETS: dict[str, str] = {
    "basic": "within 24 hours",
    "plus": "within 4 hours",
    "business": "within 1 hour",
}


@dataclass(frozen=True)
class RefundDecision:
    allowed: bool
    reason: str
    per_request_limit: float
    annual_limit: float
    remaining_annual: float


def check_refund(
    *, tier: str, contract_status: str, amount: float, refunded_this_year: float, category: str
) -> RefundDecision:
    per_request, annual = REFUND_LIMITS.get(tier, REFUND_LIMITS["basic"])
    remaining = max(annual - refunded_this_year, 0.0)

    def deny(reason: str) -> RefundDecision:
        return RefundDecision(False, reason, per_request, annual, remaining)

    if contract_status != "active":
        return deny("account_not_active")
    if amount <= 0:
        return deny("invalid_amount")
    if category == "goodwill" and amount > GOODWILL_CAP:
        return deny("exceeds_goodwill_cap")
    if amount > per_request:
        return deny("exceeds_per_request_limit")
    if amount > remaining:
        return deny("exceeds_annual_limit")
    return RefundDecision(True, "within_policy", per_request, annual, remaining - amount)
