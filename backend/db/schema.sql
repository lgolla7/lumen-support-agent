CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS policy_chunks (
    id          TEXT PRIMARY KEY,
    doc_id      TEXT NOT NULL,
    title       TEXT NOT NULL,
    section     TEXT NOT NULL,
    tiers       TEXT[] NOT NULL,
    doc_type    TEXT NOT NULL,
    content     TEXT NOT NULL,
    token_count INT NOT NULL,
    embedding   vector(1536) NOT NULL
);
CREATE INDEX IF NOT EXISTS policy_chunks_embedding_idx
    ON policy_chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS accounts (
    customer_id       TEXT PRIMARY KEY,
    email             TEXT UNIQUE NOT NULL,
    name              TEXT NOT NULL,
    tier              TEXT NOT NULL,
    contract_status   TEXT NOT NULL,
    contract_end      DATE,
    monthly_charge    NUMERIC(10, 2) NOT NULL,
    refunds_this_year NUMERIC(10, 2) NOT NULL DEFAULT 0,
    pin               TEXT NOT NULL,
    preferences       JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS refunds (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    customer_id TEXT NOT NULL REFERENCES accounts (customer_id),
    amount      NUMERIC(10, 2) NOT NULL,
    category    TEXT NOT NULL,
    reason      TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tickets (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    customer_id TEXT,
    priority    TEXT NOT NULL,
    category    TEXT NOT NULL,
    summary     TEXT NOT NULL,
    reason      TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    state      JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
