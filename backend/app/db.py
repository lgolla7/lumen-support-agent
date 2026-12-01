"""Postgres connection pool (pgvector + JSONB codecs)."""
import json
from pathlib import Path

import asyncpg
from pgvector.asyncpg import register_vector

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"

_pool: asyncpg.Pool | None = None


async def _init_connection(conn: asyncpg.Connection) -> None:
    await register_vector(conn)
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def apply_schema(dsn: str) -> None:
    # Separate connection: register_vector needs the extension to exist first.
    conn = await asyncpg.connect(dsn, statement_cache_size=0)
    try:
        await conn.execute(SCHEMA_PATH.read_text())
    finally:
        await conn.close()


async def init_pool(dsn: str) -> asyncpg.Pool:
    global _pool
    # statement_cache_size=0 keeps us compatible with PgBouncer-style poolers (Supabase/Neon).
    _pool = await asyncpg.create_pool(
        dsn, min_size=1, max_size=10, init=_init_connection, statement_cache_size=0
    )
    return _pool


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool is not initialised")
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
