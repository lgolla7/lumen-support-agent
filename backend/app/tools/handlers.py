"""The agent's tools. Each one reads/writes Postgres and enforces its own rules."""
from __future__ import annotations

import re
import secrets
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..db import pool
from ..rag.retriever import retrieve
from .policy_limits import RESPONSE_TARGETS, check_refund
from .registry import ToolContext, ToolError, ToolSpec, register

MAX_VERIFY_ATTEMPTS = 3


def _money(value: Any) -> float:
    return float(value) if value is not None else 0.0


# ---------------------------------------------------------------- verify_customer
class VerifyArgs(BaseModel):
    email: str = Field(description="Email address on the customer's account.", max_length=254)
    pin: str = Field(description="4-digit account PIN given by the customer.", pattern=r"^\d{4}$")


async def verify_customer(args: VerifyArgs, ctx: ToolContext) -> dict[str, Any]:
    session = ctx.session
    if session.failed_verifications >= MAX_VERIFY_ATTEMPTS:
        return {"verified": False, "locked": True,
                "instruction": "Verification is locked after 3 failed attempts. Escalate to a specialist."}
    row = await pool().fetchrow(
        """SELECT customer_id, name, tier, contract_status, contract_end, monthly_charge, pin
           FROM accounts WHERE lower(email) = lower($1)""",
        args.email.strip(),
    )
    if row is None or row["pin"] != args.pin:
        session.failed_verifications += 1
        remaining = MAX_VERIFY_ATTEMPTS - session.failed_verifications
        return {"verified": False, "attempts_remaining": remaining,
                "instruction": "Ask the customer to re-check their email and PIN." if remaining
                else "Verification is now locked. Escalate to a specialist."}

    customer = {
        "customer_id": row["customer_id"],
        "name": row["name"],
        "tier": row["tier"],
        "contract_status": row["contract_status"],
        "contract_end": row["contract_end"].isoformat() if row["contract_end"] else None,
        "monthly_charge": _money(row["monthly_charge"]),
    }
    session.customer = customer
    session.failed_verifications = 0
    return {"verified": True, "customer": customer}


register(ToolSpec(
    name="verify_customer",
    description="Verify the customer's identity with their account email and 4-digit PIN. Returns their "
                "plan tier, contract status and monthly charge. Required before refunds or account changes.",
    args_model=VerifyArgs, handler=verify_customer,
    label="Verifying identity and account tier",
    summarize=lambda d: (
        f"Verified {d['customer']['name']}, {d['customer']['tier'].title()} plan, contract {d['customer']['contract_status']}"
        if d.get("verified") else
        ("Verification locked" if d.get("locked") else f"Verification failed, {d.get('attempts_remaining', 0)} attempts left")
    ),
))


# ---------------------------------------------------------------- search_policies
class SearchArgs(BaseModel):
    query: str = Field(min_length=3, max_length=300,
                       description="Self-contained search query describing what policy or guide is needed.")


async def search_policies(args: SearchArgs, ctx: ToolContext) -> dict[str, Any]:
    tier = ctx.session.customer["tier"] if ctx.session.customer else None
    result = await retrieve(args.query, tier, llm=ctx.llm, trace=ctx.trace, settings=ctx.settings)
    ctx.turn.retrievals.append(result.to_dict())

    if not result.confident:
        return {
            "confident": False,
            "top_score": round(result.top_score, 3),
            "results": [],
            "instruction": "No policy matched with enough confidence. Do not answer from general knowledge. "
                           "Tell the customer you're connecting them with a specialist and call create_escalation_ticket.",
        }

    usable = result.usable()
    for chunk in usable:
        if chunk.score >= result.threshold and chunk.doc_id not in ctx.session.consulted_docs:
            ctx.session.consulted_docs.append(chunk.doc_id)
    return {
        "confident": True,
        "top_score": round(result.top_score, 3),
        "tier_scope": result.tier_scope,
        "results": [
            {"source": f"{c.title} > {c.section}", "doc_id": c.doc_id, "score": round(c.score, 3), "content": c.content}
            for c in usable
        ],
    }


register(ToolSpec(
    name="search_policies",
    description="Search Lumen Fiber's support policies and troubleshooting guides. Results are scoped to the "
                "customer's plan tier when verified. Call this before stating any policy, price, limit or timeline.",
    args_model=SearchArgs, handler=search_policies,
    label="Searching knowledge base",
    summarize=lambda d: (
        f"{len(d['results'])} source(s), top match {d['top_score']:.2f}" if d.get("confident")
        else f"No confident match (top {d.get('top_score', 0):.2f})"
    ),
))


# ---------------------------------------------------------------- issue_refund
class RefundArgs(BaseModel):
    amount: float = Field(gt=0, le=5000, description="Refund amount in USD.")
    category: Literal["outage_credit", "billing_error", "service_issue", "goodwill"]
    reason: str = Field(min_length=3, max_length=300, description="Short reason, in the customer's terms.")


async def issue_refund(args: RefundArgs, ctx: ToolContext) -> dict[str, Any]:
    if "refund-policy" not in ctx.session.consulted_docs:
        raise ToolError("policy_not_consulted",
                        "Search the refund policy with search_policies before issuing a refund.")
    customer = ctx.session.customer
    assert customer is not None
    row = await pool().fetchrow(
        "SELECT tier, contract_status, refunds_this_year FROM accounts WHERE customer_id = $1",
        customer["customer_id"],
    )
    if row is None:
        raise ToolError("account_missing", "Account record not found.")

    decision = check_refund(
        tier=row["tier"], contract_status=row["contract_status"], amount=args.amount,
        refunded_this_year=_money(row["refunds_this_year"]), category=args.category,
    )
    limits = {"per_request": decision.per_request_limit, "annual": decision.annual_limit,
              "remaining_this_year": decision.remaining_annual}
    if not decision.allowed:
        return {"approved": False, "reason": decision.reason, "limits": limits,
                "instruction": "Explain why in plain language and offer to escalate to a billing specialist."}

    amount = Decimal(str(round(args.amount, 2)))
    async with pool().acquire() as conn, conn.transaction():
        # Idempotency: a retried turn must not refund twice.
        existing = await conn.fetchval(
            """SELECT id FROM refunds WHERE session_id = $1 AND customer_id = $2 AND amount = $3
               AND created_at > now() - interval '15 minutes'""",
            ctx.session.session_id, customer["customer_id"], amount,
        )
        if existing:
            return {"approved": True, "refund_id": existing, "amount": float(amount), "already_issued": True,
                    "processing_time": "3 to 5 business days"}
        refund_id = "R-" + secrets.token_hex(3).upper()
        await conn.execute(
            "INSERT INTO refunds (id, session_id, customer_id, amount, category, reason) VALUES ($1,$2,$3,$4,$5,$6)",
            refund_id, ctx.session.session_id, customer["customer_id"], amount, args.category, args.reason,
        )
        await conn.execute(
            "UPDATE accounts SET refunds_this_year = refunds_this_year + $2 WHERE customer_id = $1",
            customer["customer_id"], amount,
        )
    return {"approved": True, "refund_id": refund_id, "amount": float(amount),
            "processing_time": "3 to 5 business days", "limits": limits}


register(ToolSpec(
    name="issue_refund",
    description="Issue a refund or bill credit to the verified customer. Enforces plan limits; returns "
                "approved=false with the reason if the request is outside policy.",
    args_model=RefundArgs, handler=issue_refund, requires_verification=True,
    label="Issuing refund",
    summarize=lambda d: (
        f"Refunded ${d['amount']:.2f} ({d['refund_id']})" if d.get("approved")
        else f"Declined: {d.get('reason', 'outside policy').replace('_', ' ')}"
    ),
))


# ---------------------------------------------------------------- update_account
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UpdateArgs(BaseModel):
    field: Literal["contact_email", "paperless_billing", "notification_preference", "plan_tier"]
    value: str = Field(max_length=254, description="New value. paperless_billing: true/false; "
                                                   "notification_preference: email/sms/none; plan_tier: basic/plus.")


async def update_account(args: UpdateArgs, ctx: ToolContext) -> dict[str, Any]:
    customer = ctx.session.customer
    assert customer is not None
    value = args.value.strip().lower()

    if args.field == "plan_tier":
        if customer["contract_status"] != "active":
            return {"updated": False, "reason": "account_not_active"}
        if value == "business" or customer["tier"] == "business":
            return {"updated": False, "reason": "requires_business_sales",
                    "instruction": "Plan changes involving Business go to business sales. Offer a ticket."}
        if value not in ("basic", "plus"):
            raise ToolError("invalid_value", "plan_tier must be basic or plus.")
        await pool().execute("UPDATE accounts SET tier = $2 WHERE customer_id = $1", customer["customer_id"], value)
        customer["tier"] = value
        return {"updated": True, "field": "plan_tier", "value": value, "effective": "next billing cycle"}

    if args.field == "contact_email" and not EMAIL_RE.match(value):
        raise ToolError("invalid_value", "That doesn't look like a valid email address.")
    if args.field == "paperless_billing":
        if value not in ("true", "false", "on", "off"):
            raise ToolError("invalid_value", "paperless_billing must be true or false.")
        value = "true" if value in ("true", "on") else "false"
    if args.field == "notification_preference" and value not in ("email", "sms", "none"):
        raise ToolError("invalid_value", "notification_preference must be email, sms or none.")

    await pool().execute(
        "UPDATE accounts SET preferences = preferences || jsonb_build_object($2::text, $3::text) WHERE customer_id = $1",
        customer["customer_id"], args.field, value,
    )
    return {"updated": True, "field": args.field, "value": value, "effective": "immediately"}


register(ToolSpec(
    name="update_account",
    description="Update a field on the verified customer's account: contact email, paperless billing, "
                "notification preference, or switching between Basic and Plus.",
    args_model=UpdateArgs, handler=update_account, requires_verification=True,
    label="Updating account",
    summarize=lambda d: (
        f"Updated {d['field'].replace('_', ' ')} to {d['value']}" if d.get("updated")
        else f"Not updated: {d.get('reason', '').replace('_', ' ')}"
    ),
))


# ---------------------------------------------------------------- create_escalation_ticket
class TicketArgs(BaseModel):
    summary: str = Field(min_length=5, max_length=1000, description="What the customer needs, for the specialist.")
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    category: Literal["billing", "refund", "outage", "account", "low_confidence", "other"] = "other"


async def create_escalation_ticket(args: TicketArgs, ctx: ToolContext) -> dict[str, Any]:
    customer = ctx.session.customer
    tier = customer["tier"] if customer else "basic"
    ticket_id = "T-" + secrets.token_hex(3).upper()
    await pool().execute(
        """INSERT INTO tickets (id, session_id, customer_id, priority, category, summary, reason)
           VALUES ($1, $2, $3, $4, $5, $6, $7)""",
        ticket_id, ctx.session.session_id, customer["customer_id"] if customer else None,
        args.priority, args.category, args.summary, ctx.turn.escalation_reason,
    )
    ctx.session.escalated = True
    ctx.session.ticket_ids.append(ticket_id)
    ticket = {"ticket_id": ticket_id, "priority": args.priority, "response_target": RESPONSE_TARGETS[tier]}
    ctx.turn.ticket = {**ticket, "reason": ctx.turn.escalation_reason}
    return ticket


register(ToolSpec(
    name="create_escalation_ticket",
    description="Hand the conversation to a human specialist by creating a ticket. Use when a request is "
                "outside policy, outside support's scope, or when no reliable policy answer exists.",
    args_model=TicketArgs, handler=create_escalation_ticket,
    label="Creating escalation ticket",
    summarize=lambda d: f"Ticket {d['ticket_id']} created, reply {d['response_target']}",
    chaos_exempt=True,  # the escalation path is the safety net; keep it reliable
))
