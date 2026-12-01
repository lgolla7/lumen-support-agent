"""Thin async OpenAI wrapper: streaming tool calls, usage capture, typed errors."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import openai
from openai import AsyncOpenAI

from .config import Settings
from .observability import LLMCall, Trace, llm_cost


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class ChatResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLMError(Exception):
    """Upstream model failure, normalised for the UI."""

    def __init__(self, code: str, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def to_event(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "retryable": self.retryable}


def map_openai_error(err: Exception) -> LLMError:
    if isinstance(err, openai.APITimeoutError):
        return LLMError("timeout", "The language model took too long to respond.", True)
    if isinstance(err, openai.RateLimitError):
        return LLMError("rate_limited", "The language model is rate limiting requests.", True)
    if isinstance(err, openai.APIConnectionError):
        return LLMError("upstream_unavailable", "Couldn't reach the language model.", True)
    if isinstance(err, openai.APIStatusError) and err.status_code >= 500:
        return LLMError("upstream_error", "The language model returned a server error.", True)
    return LLMError("llm_error", "The language model rejected the request.", False)


def _preview(messages: list[dict[str, Any]], limit: int = 2400) -> str:
    parts = []
    for m in [messages[0], *messages[-4:]] if len(messages) > 5 else messages:
        content = m.get("content")
        if content is None and m.get("tool_calls"):
            content = json.dumps([tc["function"] for tc in m["tool_calls"]])
        parts.append(f"[{m['role']}] {content}")
    text = "\n\n".join(parts)
    return text if len(text) <= limit else text[:limit] + " …"


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # The SDK retries 429/5xx/timeouts with exponential backoff.
        self.client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            timeout=settings.llm_timeout_s,
            max_retries=settings.llm_max_retries,
        )

    async def chat(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        trace: Trace,
        purpose: str,
        on_token: Callable[[str], Awaitable[None]] | None = None,
        model: str | None = None,
    ) -> ChatResult:
        model = model or self.settings.chat_model
        started = time.perf_counter()
        ttft: float | None = None
        text_parts: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        usage = None
        try:
            stream = await self.client.chat.completions.create(
                model=model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0.2,
                stream=True,
                stream_options={"include_usage": True},
                **({"tools": tools, "parallel_tool_calls": False} if tools else {}),
            )
            async for chunk in stream:
                if chunk.usage:
                    usage = chunk.usage
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if ttft is None and (delta.content or delta.tool_calls):
                    ttft = time.perf_counter()
                    trace.mark_first_token()
                if delta.content:
                    text_parts.append(delta.content)
                    if on_token:
                        await on_token(delta.content)
                for tc in delta.tool_calls or []:
                    slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function and tc.function.name:
                        slot["name"] = tc.function.name
                    if tc.function and tc.function.arguments:
                        slot["arguments"] += tc.function.arguments
        except openai.OpenAIError as err:
            raise map_openai_error(err) from err

        text = "".join(text_parts)
        tool_calls = [ToolCall(**calls[i]) for i in sorted(calls)]
        self._record(trace, model, purpose, usage, started, ttft, messages,
                     text or json.dumps([{"name": c.name, "arguments": c.arguments} for c in tool_calls]))
        return ChatResult(text=text, tool_calls=tool_calls)

    async def json(
        self, *, messages: list[dict[str, Any]], trace: Trace, purpose: str, model: str | None = None
    ) -> dict[str, Any]:
        model = model or self.settings.verifier_model
        started = time.perf_counter()
        try:
            resp = await self.client.chat.completions.create(
                model=model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0,
                response_format={"type": "json_object"},
            )
        except openai.OpenAIError as err:
            raise map_openai_error(err) from err
        content = resp.choices[0].message.content or "{}"
        self._record(trace, model, purpose, resp.usage, started, None, messages, content)
        try:
            return json.loads(content)
        except json.JSONDecodeError as err:
            raise LLMError("bad_output", "The verifier returned malformed JSON.", True) from err

    async def embed(self, texts: list[str], trace: Trace | None = None) -> list[list[float]]:
        started = time.perf_counter()
        try:
            resp = await self.client.embeddings.create(model=self.settings.embedding_model, input=texts)
        except openai.OpenAIError as err:
            raise map_openai_error(err) from err
        if trace is not None:
            tokens = resp.usage.prompt_tokens if resp.usage else 0
            trace.record_llm(LLMCall(
                model=self.settings.embedding_model, purpose="query embedding",
                prompt_tokens=tokens, completion_tokens=0,
                cost_usd=llm_cost(self.settings.embedding_model, tokens, 0),
                latency_ms=round((time.perf_counter() - started) * 1000, 1), ttft_ms=None,
                prompt_preview=" | ".join(texts)[:400], output_preview=f"{len(resp.data)} vector(s)",
            ))
        return [d.embedding for d in resp.data]

    def _record(self, trace: Trace, model: str, purpose: str, usage: Any, started: float,
                ttft: float | None, messages: list[dict[str, Any]], output: str) -> None:
        pt = getattr(usage, "prompt_tokens", 0) or 0
        ct = getattr(usage, "completion_tokens", 0) or 0
        trace.record_llm(LLMCall(
            model=model, purpose=purpose, prompt_tokens=pt, completion_tokens=ct,
            cost_usd=llm_cost(model, pt, ct),
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            ttft_ms=round((ttft - started) * 1000, 1) if ttft else None,
            prompt_preview=_preview(messages), output_preview=output[:1200],
        ))
