# Lumen Fiber Support Agent

A full-stack customer support agent for a fictional fiber internet provider. It handles chat and live voice, chains tools autonomously, refuses to answer when its sources are weak, and shows a trace of every model call, tool call, and guardrail check.

- **Live demo:** `<your-vercel-url>` (API: `<your-render-url>`)
- **Walkthrough:** `<your-loom-url>`

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Next.js (Vercel)"]
    UI[Chat UI + step rail]
    VD[Voice dock + waveform]
    OD[Observability drawer]
  end
  subgraph API["FastAPI (Render)"]
    CH["/api/chat (SSE)"]
    VS["/api/voice/session"]
    VT["/api/voice/tool"]
    ORC[Orchestrator state machine]
    GRD[Guardrails]
    TL[Tool registry]
    RET[Retriever]
  end
  PG[(Postgres + pgvector<br/>chunks, accounts, refunds,<br/>tickets, sessions)]
  OAI[OpenAI<br/>chat, embeddings]
  RT[OpenAI Realtime<br/>WebRTC]

  UI -- POST, SSE events --> CH --> ORC
  ORC --> TL --> RET --> PG
  ORC --> GRD
  ORC --> OAI
  TL --> PG
  VD -- ephemeral key --> VS
  VD <-- audio + events --> RT
  VD -- function calls --> VT --> TL
  CH -- trace event --> OD
```

The backend has four layers with one job each: `agent/` (orchestration, prompts, guardrails), `tools/` (tool implementations and the registry that runs them), `rag/` (chunking, ingestion, retrieval), and the HTTP layer in `main.py`. Both chat and voice go through the same tool registry and the same Postgres session, which is what keeps them consistent.

### Agent loop

The orchestrator (`backend/app/agent/orchestrator.py`) is an explicit state machine around an LLM tool-calling loop:

```
REASON ──tool calls──▶ ACT ──results──▶ REASON        (max 6 steps)
   └──final text──▶ GUARD ──pass─────▶ RESPOND
                       ├──escalate──▶ ESCALATE (ticket) ──▶ RESPOND
                       └──replace───▶ RESPOND (scoped refusal)
```

The model decides which tools to chain and in what order. Code decides what is allowed. That split is the main design choice in the project:

| Rule | Enforced by |
|---|---|
| Refunds and account changes need a verified identity | Tool registry (`requires_verification`) |
| Refunds need the refund policy to have been retrieved this session | `issue_refund` (`policy_not_consulted`) |
| Per-request and annual refund limits by tier, goodwill cap, inactive accounts | `tools/policy_limits.py`, a pure function with unit tests |
| Unverified users only see public docs; verified users also see their tier's docs | Retriever (`tiers && ARRAY['all', tier]`) |
| Three failed PIN attempts lock verification | `verify_customer` |
| A retried turn never double-refunds | Idempotency check in `issue_refund` |

I wrote a custom state machine instead of LangGraph. With five tools and one loop, the graph is small enough that explicit code is easier to read, test, and step through in a debugger, and it avoids a framework dependency. The node boundaries map one-to-one onto a LangGraph `StateGraph` if the flow grows.

On a 20-query eval set, in-scope scores ranged 0.451–0.724 and out-of-scope 0.096–0.419. I set the threshold at 0.43, near the middle of that gap, rather than at the edge.

### Tools

| Tool | What it does | UI status |
|---|---|---|
| `verify_customer` | Email + 4-digit PIN lookup; returns tier, contract status, monthly charge | Verifying identity and account tier |
| `search_policies` | Tier-scoped vector search with a confidence flag | Searching knowledge base |
| `issue_refund` | Refund within policy limits, recorded in Postgres | Issuing refund |
| `update_account` | Contact email, paperless billing, notifications, Basic/Plus switch | Updating account |
| `create_escalation_ticket` | Hands off to a human with a tier-based response target | Creating escalation ticket |

A typical chain: verify identity, search the refund policy, issue the refund, then answer. Each `tool_start`, `tool_retry`, and `tool_end` event streams to the UI, where it lights up a node on the step rail.

## RAG and chunking

The corpus is six Markdown policy docs in `backend/data/policies/`, each with front matter (`doc_id`, `title`, `tiers`, `doc_type`).

Chunking (`backend/app/rag/chunker.py`):

1. **Split on headings first.** Support policies are already organised by section, and a rule is only correct together with its conditions. A chunk never spans two sections, so "Plus: $150 per request" can't end up next to the Basic limits.
2. **Window long sections by paragraph**, about 400 tokens per chunk with roughly 60 tokens of paragraph overlap. Most sections here fit in one chunk; the windowing is for longer real-world docs.
3. **Prefix every chunk with `Title > Section`.** This contextual header goes into the embedding, so a short chunk like "Capped at $25" still matches queries about goodwill credits.
4. **Store tier and doc type as metadata** and filter on them in SQL, rather than hoping similarity alone keeps Business-only content away from Basic customers.

Embeddings use `text-embedding-3-small` (1536 dimensions) in pgvector with an HNSW cosine index. I chose pgvector so one Postgres instance holds chunks, accounts, refunds, tickets, and sessions, which means one service to deploy and transactional writes for refunds.

## Guardrails

There are two independent gates, then a deterministic fallback.

**Gate 1: retrieval confidence.** `search_policies` compares the top cosine similarity to `SIMILARITY_THRESHOLD`. Below it, the tool returns no content, only an instruction to escalate. If the model answers anyway, the orchestrator ignores the answer and escalates.

**Gate 2: groundedness verification.** Every final answer goes to a second, cheaper model call that compares it against the evidence in the conversation (tool outputs from the last 24 messages, so multi-turn answers are checked against earlier lookups too). The verdict is `grounded`, `conversational`, `ungrounded`, or `off_topic`, with a confidence score.

| Verdict | Action |
|---|---|
| grounded with confidence ≥ 0.6, or conversational | Answer stands; UI shows the sources it was checked against |
| ungrounded, or low confidence | Answer is retracted, a ticket is created, and the customer gets the ticket number |
| off_topic | Answer is replaced with a scoped refusal |
| verifier unavailable | Answer is shown with an "unverified" note (or escalated when `STRICT_GROUNDING=true`) |

A rejected answer never enters session memory; only the replacement does.

**Latency vs. safety.** By default tokens stream while they're generated and verification runs afterwards, so a failed answer is visibly replaced. `STRICT_GROUNDING=true` buffers the answer until it passes, which is safer but adds the verifier's latency before the first visible token.

**Calibrating the threshold.** `python -m scripts.eval_threshold` runs 10 in-scope and 10 out-of-scope queries, prints each top score, and reports the threshold that best separates them. Run it after ingesting and set `SIMILARITY_THRESHOLD` from the result.

## Voice

The browser connects straight to the OpenAI Realtime API over WebRTC (`frontend/lib/realtime.ts`). The backend only mints a short-lived client secret, so the API key never reaches the browser and audio doesn't take an extra hop through the server.

- **Same tools, same session.** When the realtime model calls a function, the browser forwards it to `/api/voice/tool`, which runs it through the same registry, verification gates, and refund limits as chat, against the same Postgres session.
- **Shared memory across modes.** Voice transcripts are written back to the session. When voice starts, the realtime instructions include the verified customer and the recent chat transcript. Someone can verify in chat, switch to voice, and ask for a refund without re-verifying, and vice versa.
- **Interruptions.** Server VAD with `interrupt_response` cancels the agent when the caller talks over it. The UI marks the cut-off reply as interrupted, and an Interrupt button sends `response.cancel` and `output_audio_buffer.clear` manually.
- **Waveform.** Two analysers render on one canvas: the agent's audio above the line, the caller's below.
- **Latency metric.** Each voice turn records time from end of speech to first audio, plus tool durations and realtime token cost, in the trace drawer.

Voice uses only the pre-generation gate (Gate 1). Post-hoc verification doesn't fit live audio, because the words have already been spoken. Refund limits and verification still apply, since they live in tool code.

## Observability

Every chat turn produces a trace with spans for the turn, each reasoning step, embedding, vector search, each tool (with redacted arguments and attempt count), and the verifier. It also records each model call with prompt and output previews, token counts, latency, time to first token, and estimated cost from a pricing table in `observability.py`. The trace streams to the drawer as the final SSE event and is persisted with the session, so it survives a reload.

## Resilience and production readiness

- **Model timeouts and rate limits:** The OpenAI SDK retries 429s, 5xx errors, and timeouts with backoff. A final failure maps to a typed error (`timeout`, `rate_limited`, `upstream_unavailable`). The turn is rolled back so retrying starts clean, and the UI shows the message with a Try again button.
- **Tool failures:** Each tool has a timeout and one automatic retry for retryable errors (shown as "Retrying" on the rail). If it still fails, the structured error goes back to the model, which can explain it or escalate. The escalation tool is exempt from chaos mode so the safety net stays up.
- **Chaos mode:** The "Simulate" menu injects tool failures (35% per attempt) or a model rate limit, for demonstrating recovery.
- **Stalled streams:** The client aborts after 45 seconds without data; the server sends keepalive comments every 15 seconds. If the client disconnects, the turn still finishes and is saved.
- **Rate limiting and cost cap:** A sliding-window limit per IP (20/min for chat and voice sessions) and a daily spend cap (`DAILY_COST_CAP_USD`) so a public demo can't be drained.
- **Concurrency:** A per-session lock serialises chat turns and voice tool calls.

## Project structure

```
backend/
  app/
    main.py              HTTP: SSE chat, voice session/tool/event, session hydration
    agent/               orchestrator.py, guard.py, prompts.py
    tools/               registry.py, handlers.py, policy_limits.py
    rag/                 chunker.py, retriever.py, ingest.py
    llm.py               OpenAI wrapper: streaming tool calls, usage, typed errors
    observability.py     traces, pricing, daily cost ledger
    session.py           JSONB session store + per-session locks
    ratelimit.py, models.py, config.py, db.py
  data/                  policies/*.md, accounts.json
  db/schema.sql
  scripts/eval_threshold.py
  tests/                 chunker, refund limits, history trimming, end-to-end agent test
frontend/
  app/                   layout, page, globals.css
  components/            SupportConsole, MessageList, StepRail, VoiceDock, Waveform, ObservabilityDrawer
  lib/                   api.ts (SSE client), realtime.ts (WebRTC), conversation.ts (reducer), types.ts
```

## Running locally

Requires Python 3.11+, Node 20+, Docker, and an OpenAI API key.

```bash
docker compose up -d                      # Postgres 16 + pgvector

cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                      # add OPENAI_API_KEY
python -m app.rag.ingest                  # chunk, embed, seed accounts
python -m scripts.eval_threshold          # optional: calibrate the threshold
uvicorn app.main:app --reload --port 8000

cd ../frontend
cp .env.example .env.local
npm install && npm run dev                # http://localhost:3000
```

Demo accounts (email / PIN): `priya@example.com` / 1234 (Basic), `marcus@example.com` / 2468 (Plus, $60 already refunded this year), `dana@example.com` / 1357 (Business), `sam@example.com` / 9999 (Plus, suspended).

## Tests

```bash
cd backend
pytest                                    # unit tests
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/support pytest
```

The integration test runs real agent turns against Postgres and pgvector with a scripted LLM. It checks the verify, search, refund chain; that an over-limit refund is declined by code; that a low-confidence answer is replaced by an escalation and never enters memory; and that a model failure rolls the turn back.

## Deployment

- **Database:** Neon or Supabase Postgres with the `vector` extension. Use the direct connection string; the pool disables prepared-statement caching, so poolers also work.
- **Backend:** Render (or Railway) using `backend/Dockerfile`; `render.yaml` is included. Set `OPENAI_API_KEY`, `DATABASE_URL`, and `CORS_ORIGINS` (your Vercel URL), then run `python -m app.rag.ingest` once from the shell. A persistent server is used instead of serverless because SSE streams and voice tool calls need long-lived requests.
- **Frontend:** Vercel with `NEXT_PUBLIC_API_URL` set to the backend URL. Voice needs HTTPS for microphone access, which Vercel provides.

## Trade-offs and next steps

- **In-memory rate limiter, locks, and cost ledger** are per process. Running more than one backend instance would need Redis or Postgres advisory locks.
- **Post-hoc verification** adds one small model call per answer. A cheaper path would skip it for purely conversational turns detected by heuristics.
- **The verifier is an LLM**, so it can be wrong. The deterministic gates (thresholds, tool rules) are the hard guarantees; the verifier is a second line.
- **Escalation on failed verification** is conservative. A next step would be one regeneration attempt with the unsupported claims fed back before escalating.
- **Model names and prices** are configurable and should be checked against current OpenAI docs. The Realtime integration targets the GA endpoints (`/v1/realtime/client_secrets` and `/v1/realtime/calls`).
