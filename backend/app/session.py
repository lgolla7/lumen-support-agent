"""Session state shared by chat and voice, persisted as JSONB in Postgres."""
from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel, Field

from .db import pool

MAX_DISPLAY_LOG = 200
MAX_TRACES = 12


class SessionState(BaseModel):
    session_id: str
    # OpenAI chat-format history (incl. tool calls). Voice transcripts land here too.
    messages: list[dict[str, Any]] = Field(default_factory=list)
    # UI-facing transcript with channel, tool steps and guardrail results.
    display_log: list[dict[str, Any]] = Field(default_factory=list)
    customer: dict[str, Any] | None = None
    failed_verifications: int = 0
    consulted_docs: list[str] = Field(default_factory=list)
    escalated: bool = False
    ticket_ids: list[str] = Field(default_factory=list)
    turns: int = 0
    total_cost_usd: float = 0.0
    total_tokens: int = 0
    traces: list[dict[str, Any]] = Field(default_factory=list)

    def log(self, entry: dict[str, Any]) -> None:
        self.display_log = (self.display_log + [entry])[-MAX_DISPLAY_LOG:]

    def add_trace(self, trace: dict[str, Any]) -> None:
        self.traces = (self.traces + [trace])[-MAX_TRACES:]

    def recent_transcript(self, limit: int = 12) -> list[dict[str, str]]:
        lines = [
            {"role": m["role"], "content": m["content"]}
            for m in self.messages
            if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str) and m["content"]
        ]
        return lines[-limit:]

    def public_view(self) -> dict[str, Any]:
        c = self.customer
        return {
            "session_id": self.session_id,
            "messages": self.display_log,
            "customer": {"name": c["name"], "tier": c["tier"], "contract_status": c["contract_status"]} if c else None,
            "escalated": self.escalated,
            "ticket_ids": self.ticket_ids,
            "traces": self.traces,
            "totals": {"turns": self.turns, "cost_usd": round(self.total_cost_usd, 6), "tokens": self.total_tokens},
        }


class SessionStore:
    async def load(self, session_id: str) -> SessionState:
        row = await pool().fetchrow("SELECT state FROM sessions WHERE id = $1", session_id)
        if row is None:
            return SessionState(session_id=session_id)
        return SessionState.model_validate(row["state"])

    async def save(self, state: SessionState) -> None:
        await pool().execute(
            """INSERT INTO sessions (id, state, updated_at) VALUES ($1, $2, now())
               ON CONFLICT (id) DO UPDATE SET state = EXCLUDED.state, updated_at = now()""",
            state.session_id,
            state.model_dump(mode="json"),
        )


store = SessionStore()

# Serialises turns per session inside one process (chat + voice tool calls).
# Multi-instance deployments would swap this for a Redis/Postgres advisory lock.
_locks: dict[str, asyncio.Lock] = {}


def lock_for(session_id: str) -> asyncio.Lock:
    lock = _locks.get(session_id)
    if lock is None:
        lock = _locks[session_id] = asyncio.Lock()
    return lock
