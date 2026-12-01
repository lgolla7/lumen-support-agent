"""End-to-end agent turn against a real Postgres+pgvector, with a scripted fake LLM.

Runs only when TEST_DATABASE_URL is set, e.g.
  TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/support OPENAI_API_KEY=x pytest
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re

import pytest

DSN = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")


def fake_vector(text: str, dim: int = 1536) -> list[float]:
    v = [0.0] * dim
    for w in re.findall(r"[a-z]+", text.lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % dim] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class ScriptedLLM:
    """Plays back a fixed list of chat responses; embeddings via the hashing trick."""

    def __init__(self, script, verdict="grounded"):
        from app.llm import ChatResult, ToolCall

        self.script = [ChatResult(text=t, tool_calls=[ToolCall(f"c{i}", n, json.dumps(a)) for i, (n, a) in enumerate(calls)])
                       for t, calls in script]
        self.verdict = verdict

    async def chat(self, *, on_token=None, **_):
        result = self.script.pop(0)
        if on_token and result.text and not result.tool_calls:
            await on_token(result.text)
        return result

    async def json(self, **_):
        return {"verdict": self.verdict, "confidence": 0.9, "unsupported_claims": []}

    async def embed(self, texts, trace=None):
        return [fake_vector(t) for t in texts]


async def _setup():
    from app.config import get_settings
    from app.db import apply_schema, init_pool, pool
    from app.rag import ingest as ingest_mod

    settings = get_settings()
    await apply_schema(DSN)
    await init_pool(DSN)
    ingest_mod.LLMClient = lambda s: ScriptedLLM([])  # type: ignore[assignment]
    ingest_mod.init_pool = lambda dsn: asyncio.sleep(0)  # reuse pool
    ingest_mod.close_pool = lambda: asyncio.sleep(0)
    await ingest_mod.ingest()
    await pool().execute("DELETE FROM refunds; UPDATE accounts SET refunds_this_year = 60 WHERE customer_id='C-1002'")
    return settings


async def _turn(llm, text, session, settings, chaos="off"):
    from app.agent.orchestrator import run_turn
    from app.observability import Trace

    events = []

    async def emit(e, d):
        events.append((e, d))

    await run_turn(session=session, user_text=text, llm=llm, trace=Trace(session.session_id, "chat"),
                   emit=emit, chaos=chaos, settings=settings)
    return events


def test_full_refund_chain_and_low_confidence_escalation(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)
    monkeypatch.setenv("SIMILARITY_THRESHOLD", "0.2")

    async def scenario():
        from app.config import get_settings
        from app.db import close_pool
        from app.session import SessionState

        get_settings.cache_clear()
        settings = await _setup()
        session = SessionState(session_id="test-session-1")

        # 1) verify -> search refund policy -> issue refund -> answer
        llm = ScriptedLLM([
            ("", [("verify_customer", {"email": "marcus@example.com", "pin": "2468"})]),
            ("", [("search_policies", {"query": "refund limits per request plus plan"})]),
            ("", [("issue_refund", {"amount": 40, "category": "outage_credit", "reason": "outage"})]),
            ("Done: $40 refunded, 3 to 5 business days.", []),
        ])
        events = await _turn(llm, "I had an outage, refund $40 please", session, settings)
        names = [d["name"] for e, d in events if e == "tool_end"]
        assert names == ["verify_customer", "search_policies", "issue_refund"]
        assert all(d["ok"] for e, d in events if e == "tool_end")
        refund_end = [d for e, d in events if e == "tool_end" and d["name"] == "issue_refund"][0]
        assert refund_end["summary"].startswith("Refunded $40.00")
        assert [d["action"] for e, d in events if e == "guardrail"] == ["pass"]

        # 2) over-limit refund is declined by code, not by the model
        llm = ScriptedLLM([
            ("", [("issue_refund", {"amount": 400, "category": "service_issue", "reason": "bad month"})]),
            ("That's above your plan limit.", []),
        ])
        events = await _turn(llm, "refund 400", session, settings)
        end = [d for e, d in events if e == "tool_end"][0]
        assert end["summary"] == "Declined: exceeds per request limit"

        # 3) out-of-scope query: no confident match -> forced escalation even if the model answers
        settings.similarity_threshold = 0.95
        llm = ScriptedLLM([
            ("", [("search_policies", {"query": "who won the football game"})]),
            ("The home team won 3-1.", []),
        ])
        events = await _turn(llm, "who won the football game?", session, settings)
        guard = [d for e, d in events if e == "guardrail"][0]
        assert guard["action"] == "escalate" and guard["verdict"] == "low_retrieval_confidence"
        replaced = [d["text"] for e, d in events if e == "answer_replaced"][0]
        assert "ticket number is T-" in replaced
        assert session.messages[-1]["content"] == replaced  # hallucination never enters memory

        # 4) simulated LLM outage rolls back the turn cleanly
        before = len(session.messages)
        events = await _turn(ScriptedLLM([]), "hello?", session, settings, chaos="llm")
        assert events[-1][0] == "error" and events[-1][1]["retryable"]
        assert len(session.messages) == before
        await close_pool()

    asyncio.run(scenario())
