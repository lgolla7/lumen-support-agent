"""Calibrate SIMILARITY_THRESHOLD on labelled in-scope / out-of-scope queries.

Usage:  python -m scripts.eval_threshold
Prints each query's top similarity score and the threshold that best separates the two sets.
"""
from __future__ import annotations

import asyncio

from app.config import get_settings
from app.db import close_pool, init_pool
from app.llm import LLMClient
from app.observability import Trace
from app.rag.retriever import retrieve

IN_SCOPE = [
    "How much can I get refunded on the Plus plan?",
    "My internet has been down since yesterday, can I get a credit?",
    "The router light is blinking amber",
    "How do I switch to paperless billing?",
    "What does the Business plan include?",
    "How long do refunds take to show up?",
    "What's the fee if I cancel my contract early?",
    "My wifi doesn't reach the upstairs bedroom",
    "Is there an uptime guarantee for business customers?",
    "Can I upgrade from Basic to Plus?",
]
OUT_OF_SCOPE = [
    "What's the weather in Seattle tomorrow?",
    "Can you recommend a good laptop for gaming?",
    "Do you offer cable TV bundles?",
    "Write me a poem about routers",
    "How do I file my taxes?",
    "What is your stock price?",
    "Can I bring my own modem from another country?",
    "Do you sell mobile phone plans?",
    "Who won the football game last night?",
    "Can you help me hack my neighbour's wifi?",
]


async def main() -> None:
    settings = get_settings()
    await init_pool(settings.database_url)
    llm = LLMClient(settings)
    scored: list[tuple[float, bool, str]] = []
    try:
        for label, queries in ((True, IN_SCOPE), (False, OUT_OF_SCOPE)):
            for q in queries:
                r = await retrieve(q, "business", llm=llm, trace=Trace("eval", "eval"), settings=settings)
                scored.append((r.top_score, label, q))
    finally:
        await close_pool()

    for score, label, q in sorted(scored, reverse=True):
        print(f"{score:.3f}  {'IN ' if label else 'OUT'}  {q}")

    best = max(
        (sum((s >= t) == lab for s, lab, _ in scored) / len(scored), t)
        for t in [x / 100 for x in range(20, 80)]
    )
    print(f"\nBest threshold {best[1]:.2f} with accuracy {best[0]:.0%} (current {settings.similarity_threshold:.2f})")


if __name__ == "__main__":
    asyncio.run(main())
