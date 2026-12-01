"""Tool registry: schemas, verification gates, retries and chaos injection."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, ValidationError

from ..config import Settings
from ..llm import LLMClient
from ..observability import Trace
from ..session import SessionState

logger = logging.getLogger(__name__)

Emit = Callable[[str, dict[str, Any]], Awaitable[None]]
SENSITIVE_ARGS = {"pin"}


class ToolError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass
class TurnContext:
    """Facts gathered during one user turn, read by the guardrail."""

    retrievals: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    ticket: dict[str, Any] | None = None
    escalation_reason: str = "requested_by_agent"


@dataclass
class ToolContext:
    session: SessionState
    trace: Trace
    llm: LLMClient
    settings: Settings
    turn: TurnContext
    chaos: str = "off"
    emit: Emit | None = None


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Any, ToolContext], Awaitable[dict[str, Any]]]
    label: str  # shown in the UI while the tool runs
    summarize: Callable[[dict[str, Any]], str]
    requires_verification: bool = False
    timeout_s: float = 10.0
    chaos_exempt: bool = False


@dataclass
class ToolResult:
    name: str
    ok: bool
    data: dict[str, Any] | None
    error: dict[str, Any] | None
    duration_ms: float
    attempts: int
    summary: str

    def model_payload(self) -> dict[str, Any]:
        """What the LLM sees as the tool output."""
        if self.ok:
            return self.data or {}
        return {"error": self.error}


REGISTRY: dict[str, ToolSpec] = {}


def register(spec: ToolSpec) -> None:
    REGISTRY[spec.name] = spec


def _parameters(spec: ToolSpec) -> dict[str, Any]:
    schema = spec.args_model.model_json_schema()
    schema.pop("title", None)
    return schema


def chat_tool_schemas() -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": s.name, "description": s.description, "parameters": _parameters(s)}}
        for s in REGISTRY.values()
    ]


def realtime_tool_schemas() -> list[dict[str, Any]]:
    return [
        {"type": "function", "name": s.name, "description": s.description, "parameters": _parameters(s)}
        for s in REGISTRY.values()
    ]


def redact(args: dict[str, Any]) -> dict[str, Any]:
    return {k: ("••••" if k in SENSITIVE_ARGS else v) for k, v in args.items()}


def _fail(name: str, code: str, message: str, started: float, attempts: int = 0, retryable: bool = False) -> ToolResult:
    return ToolResult(
        name=name, ok=False, data=None,
        error={"code": code, "message": message, "retryable": retryable},
        duration_ms=round((time.perf_counter() - started) * 1000, 1), attempts=attempts,
        summary=message,
    )


async def execute_tool(name: str, raw_args: str, ctx: ToolContext, call_id: str = "") -> ToolResult:
    started = time.perf_counter()
    spec = REGISTRY.get(name)
    if spec is None:
        return _fail(name, "unknown_tool", f"No tool named {name}.", started)
    try:
        args_dict = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return _fail(name, "invalid_json", "Tool arguments were not valid JSON.", started)
    try:
        args = spec.args_model.model_validate(args_dict)
    except ValidationError as err:
        detail = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in err.errors())
        return _fail(name, "invalid_arguments", detail, started)
    if spec.requires_verification and not ctx.session.customer:
        return _fail(name, "identity_not_verified",
                     "Verify the customer's identity with verify_customer before using this tool.", started)

    attempts = 0
    with ctx.trace.span(f"tool.{name}", "tool", args=redact(args_dict)) as span:
        while True:
            attempts += 1
            try:
                if ctx.chaos == "tools" and not spec.chaos_exempt and random.random() < ctx.settings.chaos_failure_rate:
                    await asyncio.sleep(0.25)
                    raise ToolError("upstream_unavailable", f"{name} backend did not respond (simulated).", True)
                data = await asyncio.wait_for(spec.handler(args, ctx), timeout=spec.timeout_s)
                span.meta["attempts"] = attempts
                return ToolResult(
                    name=name, ok=True, data=data, error=None,
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                    attempts=attempts, summary=spec.summarize(data),
                )
            except asyncio.TimeoutError:
                error = ToolError("timeout", f"{name} timed out after {spec.timeout_s:.0f}s.", True)
            except ToolError as err:
                error = err
            except Exception:  # noqa: BLE001 - surface as a structured tool failure
                logger.exception("tool %s crashed", name)
                error = ToolError("internal_error", f"{name} failed unexpectedly.", False)

            if error.retryable and attempts < 2:
                if ctx.emit:
                    await ctx.emit("tool_retry", {"id": call_id, "name": name, "attempt": attempts + 1,
                                                  "message": error.message})
                await asyncio.sleep(0.4 * attempts)
                continue
            span.status = "error"
            span.meta.update(attempts=attempts, error=error.code)
            return _fail(name, error.code, error.message, started, attempts, error.retryable)
