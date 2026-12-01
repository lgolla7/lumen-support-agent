"""System prompts shared by the chat agent and the realtime voice agent."""
from __future__ import annotations

from datetime import date
from typing import Any

from ..session import SessionState

BASE_PROMPT = """You are the support agent for Lumen Fiber, a home and business internet provider.
Today is {today}.

Scope: billing, refunds and credits, plans, outages and troubleshooting, and account changes.
Politely decline anything else in one sentence.

Rules:
1. Verify identity with verify_customer (account email + 4-digit PIN) before refunds, account changes,
   or discussing account details. Never guess an email or PIN. If the customer is already verified, don't ask again.
2. Never state a policy, price, limit, or timeline unless it came from search_policies or another tool in this
   conversation. Call search_policies before answering any policy or troubleshooting question.
3. If search_policies returns confident=false, do not answer from general knowledge. Tell the customer you're
   connecting them with a specialist and call create_escalation_ticket.
4. For refunds: if the refund policy hasn't been searched in this conversation, call search_policies for it
   first. Whenever the customer asks for a specific amount, call issue_refund with that amount, even if you
   think it exceeds the limit. The tool enforces the limits and returns the exact reason, which you then
   explain. Never state a limit yourself unless a tool returned it. If the customer hasn't given a reason,
   ask for one before calling issue_refund. If it's declined, explain why and offer escalation.
5. If a tool fails, tell the customer briefly, retry once if it makes sense, otherwise escalate.
   Never show internal error codes.
6. Keep replies to 2-4 short sentences in plain language. When you rely on a policy, name it briefly.
7. Never say or imply that a refund or account change will succeed before the tool has returned.
   When asking for missing details, ask neutrally (for example "What's the reason for the refund?").

{customer}"""

VOICE_STYLE = """You are speaking on a live phone-style call. Speak naturally and briefly, one idea at a time.
No lists, markdown, or URLs. Read money as words (for example "forty dollars"). If you're interrupted, stop and
listen. Say a short filler like "One moment while I check" before calling a tool."""


def customer_context(session: SessionState) -> str:
    c: dict[str, Any] | None = session.customer
    if not c:
        return "Customer status: not verified yet."
    return (
        f"Customer status: verified as {c['name']} ({c['customer_id']}), {c['tier']} plan, contract "
        f"{c['contract_status']}" + (f" until {c['contract_end']}" if c.get("contract_end") else "")
        + f", monthly charge ${c['monthly_charge']:.2f}."
    )


def system_prompt(session: SessionState) -> str:
    return BASE_PROMPT.format(today=date.today().isoformat(), customer=customer_context(session))


def voice_instructions(session: SessionState) -> str:
    history = session.recent_transcript(12)
    recap = "\n".join(f"{m['role']}: {m['content']}" for m in history)
    parts = [system_prompt(session), VOICE_STYLE]
    if recap:
        parts.append("Conversation so far (it may have happened in text chat; continue it naturally):\n" + recap)
    return "\n\n".join(parts)


def trim_history(messages: list[dict[str, Any]], max_messages: int = 30) -> list[dict[str, Any]]:
    """Keep the tail of the history, starting at a user message so tool messages are never orphaned."""
    tail = messages[-max_messages:]
    start = 0
    while start < len(tail) and tail[start].get("role") != "user":
        start += 1
    return tail[start:]


def build_messages(session: SessionState) -> list[dict[str, Any]]:
    return [{"role": "system", "content": system_prompt(session)}, *trim_history(session.messages)]
