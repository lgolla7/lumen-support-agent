"""Chunk + embed the policy corpus and seed mock accounts.

Usage:  python -m app.rag.ingest
"""
from __future__ import annotations

import asyncio
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np

from ..config import get_settings
from ..db import apply_schema, close_pool, init_pool, pool
from ..llm import LLMClient
from .chunker import chunk_document

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


async def ingest() -> None:
    settings = get_settings()
    await apply_schema(settings.database_url)
    await init_pool(settings.database_url)
    llm = LLMClient(settings)
    try:
        chunks = []
        for path in sorted((DATA_DIR / "policies").glob("*.md")):
            doc_chunks = chunk_document(path.read_text(), fallback_id=path.stem)
            chunks.extend(doc_chunks)
            print(f"{path.name:32} {len(doc_chunks):2} chunks")

        vectors: list[list[float]] = []
        for i in range(0, len(chunks), 64):
            vectors.extend(await llm.embed([c.content for c in chunks[i:i + 64]]))

        async with pool().acquire() as conn, conn.transaction():
            await conn.execute("DELETE FROM policy_chunks")
            await conn.executemany(
                """INSERT INTO policy_chunks
                   (id, doc_id, title, section, tiers, doc_type, content, token_count, embedding)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)""",
                [(c.id, c.doc_id, c.title, c.section, list(c.tiers), c.doc_type, c.content,
                  c.token_count, np.array(v, dtype=np.float32)) for c, v in zip(chunks, vectors)],
            )

            accounts = json.loads((DATA_DIR / "accounts.json").read_text())
            for a in accounts:
                await conn.execute(
                    """INSERT INTO accounts (customer_id, email, name, tier, contract_status,
                           contract_end, monthly_charge, refunds_this_year, pin, preferences)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                       ON CONFLICT (customer_id) DO UPDATE SET
                           email = EXCLUDED.email, name = EXCLUDED.name, tier = EXCLUDED.tier,
                           contract_status = EXCLUDED.contract_status, contract_end = EXCLUDED.contract_end,
                           monthly_charge = EXCLUDED.monthly_charge,
                           refunds_this_year = EXCLUDED.refunds_this_year,
                           pin = EXCLUDED.pin, preferences = EXCLUDED.preferences""",
                    a["customer_id"], a["email"], a["name"], a["tier"], a["contract_status"],
                    date.fromisoformat(a["contract_end"]) if a.get("contract_end") else None,
                    Decimal(str(a["monthly_charge"])), Decimal(str(a.get("refunds_this_year", 0))), a["pin"], a.get("preferences", {}),
                )
        print(f"Ingested {len(chunks)} chunks and {len(accounts)} accounts.")
    finally:
        await close_pool()


if __name__ == "__main__":
    asyncio.run(ingest())
