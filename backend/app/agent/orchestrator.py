"""Agent orchestrator: an explicit state machine wrapped around an LLM tool-calling loop.

    REASON ──tool calls──▶ ACT ──results──▶ REASON   (bounded by MAX_AGENT_STEPS)
       │
       └─final text──▶ GUARD ──pass──────▶ RESPOND
                          ├──escalate──▶ ESCALATE (ticket) ──▶ RESPOND
                          └──replace───▶ RESPOND (scoped refusal)

The LLM decides *which* tools to chain; code decides what is allowed (verification gates,
refund limits, confidence thresholds) and what the customer finally sees.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Awaitable, Callable

from ..config import Settings
from ..llm import LLMClient, LLMError
from ..observability import Trace
from ..session import SessionState
from ..tools import handlers  # noqa: F401  (registers tools)
from ..tools.registry import REGISTRY, ToolContext, TurnContext, chat_tool_schemas, execute_tool, redact
from .guard import GuardDecision, evaluate_answer
from .prompts import build_messages

Emit = Callable[[str, dict[str, Any]], Awaitable[None]]

ESCALATION_REPLY = ("I want to make sure you get an accurate answer, so I've passed this to a specialist. "
                    "Your ticket number is {ticket_id}, and you can expect a reply {target}.")
ESCALATION_FAILED_REPLY = ("I couldn't find a reliable answer, and I wasn't able to open a ticket just now. "
                           "Please try again in a moment or call 1-800-555-0199 to reach a specialist.")
OFF_TOPIC_REPLY = ("I can only help with Lumen Fiber service, billing, and account questions. "
                   "Is there anything about your internet service I can help with?")


async def run_tool_with_events(name: str, raw_args: str, call_id: str, ctx: ToolContext) -> dict[str, Any]:
    """Execute a tool, streaming start/end events and recording the step for the UI."""
    spec = REGISTRY.get(name)
    label = spec.label if spec else f"Running {name}"
    try:
        shown_args = redact(json.loads(raw_args or "{}"))
    except json.JSONDecodeError:
        shown_args = {}
    if ctx.emit:
        await ctx.emit("tool_start", {"id": call_id, "name": name, "label": label, "args": shown_args})

    result = await execute_tool(name, raw_args, ctx, call_id=call_id)
    step = {"id": call_id, "name": name, "label": label, "status": "done" if result.ok else "error",
            "summary": result.summary, "duration_ms": result.duration_ms, "attempts": result.attempts}
    ctx.turn.steps.append(step)
    if ctx.emit:
        await ctx.emit("tool_end", {**step, "ok": result.ok})
        if result.ok and name == "create_escalation_ticket" and ctx.turn.ticket:
            await ctx.emit("escalation", ctx.turn.ticket)
    return result.model_payload()


async def _reason_loop(ctx: ToolContext, llm: LLMClient, settings: Settings) -> tuple[str | None, bool]:
    """Returns (final_text, already_streamed). final_text is None if the step budget ran out."""
    session, emit = ctx.session, ctx.emit
    assert emit is not None
    buffer = settings.strict_grounding

    for step in range(settings.max_agent_steps):
        if ctx.chaos == "llm" and step == 0:
            raise LLMError("rate_limited", "The language model is rate limiting requests (simulated).", True)
        await emit("status", {"stage": "thinking", "label": "Thinking" if step == 0 else "Reviewing results"})

        async def on_token(token: str) -> None:
            if not buffer:
                await emit("token", {"text": token})

        with ctx.trace.span(f"agent.reason#{step + 1}", "llm"):
            result = await llm.chat(
                messages=build_messages(session), tools=chat_tool_schemas(), trace=ctx.trace,
                purpose=f"reasoning step {step + 1}", on_token=on_token,
            )

        if not result.tool_calls:
            return result.text.strip(), not buffer

        session.messages.append({
            "role": "assistant",
            "content": result.text or None,
            "tool_calls": [{"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                           for c in result.tool_calls],
        })
        if result.text and not buffer:
            await emit("token", {"text": "\n\n"})
        for call in result.tool_calls:
            output = await run_tool_with_events(call.name, call.arguments, call.id, ctx)
            session.messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(output)})

    return None, False


async def _escalate(ctx: ToolContext, user_text: str, reason: str) -> str:
    if not ctx.turn.ticket:
        ctx.turn.escalation_reason = reason
        args = {"summary": f"Auto-escalated ({reason}). Customer said: {user_text[:400]}",
                "priority": "normal", "category": "low_confidence"}
        await run_tool_with_events("create_escalation_ticket", json.dumps(args), f"auto_{uuid.uuid4().hex[:8]}", ctx)
    if ctx.turn.ticket:
        return ESCALATION_REPLY.format(ticket_id=ctx.turn.ticket["ticket_id"], target=ctx.turn.ticket["response_target"])
    return ESCALATION_FAILED_REPLY


async def run_turn(
    *, session: SessionState, user_text: str, llm: LLMClient, trace: Trace,
    emit: Emit, chaos: str, settings: Settings,
) -> None:
    checkpoint = len(session.messages)
    session.messages.append({"role": "user", "content": user_text})
    session.turns += 1
    turn = TurnContext()
    ctx = ToolContext(session=session, trace=trace, llm=llm, settings=settings, turn=turn, chaos=chaos, emit=emit)

    # REASON / ACT
    try:
        answer, streamed = await _reason_loop(ctx, llm, settings)
    except LLMError as err:
        # Roll back the turn so a retry starts clean. Tool side effects are idempotent.
        del session.messages[checkpoint:]
        session.turns -= 1
        await emit("error", err.to_event())
        return

    # GUARD
    if answer is None:
        decision = GuardDecision("escalate", "step_budget_exhausted",
                                 f"No answer within {settings.max_agent_steps} reasoning steps.")
    else:
        await emit("status", {"stage": "verifying", "label": "Checking answer against sources"})
        decision = await evaluate_answer(session=session, user_text=user_text, answer=answer, turn=turn,
                                         llm=llm, trace=trace, settings=settings)

    # ESCALATE / RESPOND
    if decision.action == "escalate":
        answer = await _escalate(ctx, user_text, decision.verdict)
        await emit("answer_replaced", {"text": answer})
    elif decision.action == "replace":
        answer = OFF_TOPIC_REPLY
        await emit("answer_replaced", {"text": answer})
    elif not streamed:
        await emit("answer_replaced", {"text": answer})  # strict mode: release the verified answer

    guard_event = decision.to_event()
    await emit("guardrail", guard_event)
    session.messages.append({"role": "assistant", "content": answer})
    session.log({"role": "user", "channel": "chat", "text": user_text})
    session.log({"role": "assistant", "channel": "chat", "text": answer, "steps": turn.steps,
                 "guardrail": guard_event, "escalation": turn.ticket})
    await emit("done", {"escalated": bool(turn.ticket)})
