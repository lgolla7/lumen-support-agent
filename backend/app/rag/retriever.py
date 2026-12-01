"""Tier-scoped vector search with a similarity confidence gate."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np

from ..config import Settings
from ..db import pool
from ..llm import LLMClient
from ..observability import Trace


@dataclass
class RetrievedChunk:
    id: str
    doc_id: str
    title: str
    section: str
    content: str
    score: float


@dataclass
class RetrievalResult:
    query: str
    tier_scope: list[str]
    threshold: float
    chunks: list[RetrievedChunk] = field(default_factory=list)

    @property
    def top_score(self) -> float:
        return max((c.score for c in self.chunks), default=0.0)

    @property
    def confident(self) -> bool:
        return self.top_score >= self.threshold

    def usable(self, margin: float = 0.05) -> list[RetrievedChunk]:
        """Chunks close enough to the threshold to show the model."""
        return [c for c in self.chunks if c.score >= self.threshold - margin] or self.chunks[:1]

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "tier_scope": self.tier_scope,
            "threshold": self.threshold,
            "top_score": round(self.top_score, 4),
            "confident": self.confident,
            "chunks": [asdict(c) for c in self.chunks],
        }


async def retrieve(
    query: str, tier: str | None, *, llm: LLMClient, trace: Trace, settings: Settings
) -> RetrievalResult:
    # Unverified users only see public ("all") docs; verified users also see their tier's docs.
    scope = ["all"] + ([tier] if tier else [])
    with trace.span("rag.embed", "rag"):
        [vector] = await llm.embed([query], trace)
    with trace.span("rag.search", "rag", tiers=scope) as span:
        rows = await pool().fetch(
            """SELECT id, doc_id, title, section, content, 1 - (embedding <=> $1) AS score
               FROM policy_chunks
               WHERE tiers && $2::text[]
               ORDER BY embedding <=> $1
               LIMIT $3""",
            np.array(vector, dtype=np.float32),
            scope,
            settings.retrieval_top_k,
        )
        result = RetrievalResult(
            query=query, tier_scope=scope, threshold=settings.similarity_threshold,
            chunks=[RetrievedChunk(**{k: r[k] for k in ("id", "doc_id", "title", "section", "content")},
                                   score=float(r["score"])) for r in rows],
        )
        span.meta.update(top_score=round(result.top_score, 4), confident=result.confident, hits=len(rows))
    return result
