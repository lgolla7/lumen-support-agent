"""FastAPI app: streaming chat (SSE), realtime voice bridge, session hydration."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from .agent.orchestrator import run_turn
from .agent.prompts import voice_instructions
from .config import get_settings
from .db import apply_schema, close_pool, init_pool
from .llm import LLMClient
from .models import ChatRequest, VoiceEventRequest, VoiceSessionRequest, VoiceToolRequest
from .observability import Trace, ledger, realtime_cost
from .ratelimit import SlidingWindowLimiter, make_dependency
from .session import lock_for, store
from .tools.registry import REGISTRY, ToolContext, TurnContext, execute_tool, realtime_tool_schemas

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("lumen")
settings = get_settings()

rate_limited = make_dependency(SlidingWindowLimiter(settings.rate_limit_per_minute))
voice_tool_limited = make_dependency(SlidingWindowLimiter(settings.rate_limit_per_minute * 3))

HEARTBEAT_S = 15.0


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await apply_schema(settings.database_url)
    await init_pool(settings.database_url)
    app.state.llm = LLMClient(settings)
    yield
    await close_pool()


app = FastAPI(title="Lumen Fiber Support Agent", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=settings.cors_origin_list, allow_methods=["*"], allow_headers=["*"],
)


def _check_budget() -> None:
    if ledger.over_cap(settings.daily_cost_cap_usd):
        raise HTTPException(503, detail={
            "code": "budget_exhausted",
            "message": "The demo has reached today's usage budget. Please try again tomorrow.",
            "retryable": False,
        })


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/session/{session_id}")
async def get_session(session_id: str) -> dict[str, Any]:
    if not 8 <= len(session_id) <= 64:
        raise HTTPException(400, detail={"code": "bad_session", "message": "Invalid session id.", "retryable": False})
    return (await store.load(session_id)).public_view()


@app.post("/api/chat", dependencies=[Depends(rate_limited)])
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    _check_budget()
    llm: LLMClient = request.app.state.llm
    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    async def emit(event: str, data: dict[str, Any]) -> None:
        await queue.put((event, data))

    async def runner() -> None:
        async with lock_for(req.session_id):
            session = await store.load(req.session_id)
            trace = Trace(req.session_id, "chat", label=req.message[:60])
            try:
                with trace.span("turn", "turn"):
                    await run_turn(session=session, user_text=req.message, llm=llm, trace=trace,
                                   emit=emit, chaos=req.chaos, settings=settings)
            except Exception:  # noqa: BLE001
                logger.exception("turn failed")
                await emit("error", {"code": "internal_error",
                                     "message": "Something went wrong on our side. Please try again.",
                                     "retryable": True})
            finally:
                trace.finish()
                trace_dict = trace.to_dict()
                ledger.add(trace.total_cost)
                session.total_cost_usd += trace.total_cost
                session.total_tokens += trace.total_tokens
                session.add_trace(trace_dict)
                try:
                    await store.save(session)
                except Exception:  # noqa: BLE001
                    logger.exception("session save failed")
                await emit("trace", trace_dict)
                await queue.put(None)

    async def stream() -> AsyncIterator[str]:
        task = asyncio.create_task(runner())
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_S)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                yield _sse(*item)
        finally:
            # If the client disconnects, the turn still finishes and persists.
            if not task.done():
                task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ voice
@app.post("/api/voice/session", dependencies=[Depends(rate_limited)])
async def voice_session(req: VoiceSessionRequest) -> dict[str, Any]:
    """Mint an ephemeral Realtime client secret. The browser connects to OpenAI directly over WebRTC."""
    _check_budget()
    session = await store.load(req.session_id)
    body = {
        "expires_after": {"anchor": "created_at", "seconds": 600},
        "session": {
            "type": "realtime",
            "model": settings.realtime_model,
            "instructions": voice_instructions(session),
            "tools": realtime_tool_schemas(),
            "tool_choice": "auto",
            "audio": {
                "input": {
                    "transcription": {"model": settings.transcription_model},
                    "turn_detection": {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300,
                                       "silence_duration_ms": 500, "create_response": True,
                                       "interrupt_response": True},
                },
                "output": {"voice": settings.realtime_voice},
            },
        },
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                "https://api.openai.com/v1/realtime/client_secrets",
                headers={"Authorization": f"Bearer {settings.openai_api_key}"}, json=body,
            )
        resp.raise_for_status()
    except httpx.HTTPError as err:
        logger.warning("realtime session failed: %s %s", err, getattr(getattr(err, "response", None), "text", ""))
        raise HTTPException(502, detail={"code": "voice_unavailable",
                                         "message": "Couldn't start a voice session. Try again or continue in chat.",
                                         "retryable": True}) from err
    data = resp.json()
    return {"client_secret": data["value"], "expires_at": data.get("expires_at"), "model": settings.realtime_model}


@app.post("/api/voice/tool", dependencies=[Depends(voice_tool_limited)])
async def voice_tool(req: VoiceToolRequest, request: Request) -> dict[str, Any]:
    """Runs a tool requested by the realtime model, using the same code and session as chat."""
    llm: LLMClient = request.app.state.llm
    async with lock_for(req.session_id):
        session = await store.load(req.session_id)
        trace = Trace(req.session_id, "voice", label=f"voice tool {req.name}")
        ctx = ToolContext(session=session, trace=trace, llm=llm, settings=settings,
                          turn=TurnContext(), chaos="tools" if req.chaos == "tools" else "off")
        result = await execute_tool(req.name, req.arguments, ctx, call_id=req.call_id)
        trace.finish()
        ledger.add(trace.total_cost)
        session.total_cost_usd += trace.total_cost
        session.total_tokens += trace.total_tokens
        await store.save(session)
    spec = REGISTRY.get(req.name)
    return {
        "ok": result.ok,
        "output": json.dumps(result.model_payload()),
        "label": spec.label if spec else req.name,
        "summary": result.summary,
        "duration_ms": result.duration_ms,
        "attempts": result.attempts,
        "cost_usd": round(trace.total_cost, 6),
        "escalation": ctx.turn.ticket,
    }


@app.post("/api/voice/event", dependencies=[Depends(voice_tool_limited)])
async def voice_event(req: VoiceEventRequest) -> dict[str, Any]:
    """Persists voice transcripts (shared memory with chat) and realtime usage."""
    cost = 0.0
    async with lock_for(req.session_id):
        session = await store.load(req.session_id)
        if req.type == "transcript" and req.role and req.text:
            session.messages.append({"role": req.role, "content": req.text})
            entry: dict[str, Any] = {"role": req.role, "channel": "voice", "text": req.text}
            if req.role == "assistant":
                entry.update(steps=req.steps, interrupted=req.interrupted)
            else:
                session.turns += 1
            session.log(entry)
        elif req.type == "usage" and req.usage:
            cost = realtime_cost(settings.realtime_model, req.usage)
            ledger.add(cost)
            session.total_cost_usd += cost
            session.total_tokens += int(req.usage.get("total_tokens", 0) or 0)
        await store.save(session)
    return {"ok": True, "cost_usd": round(cost, 6)}
