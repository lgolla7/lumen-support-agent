"""Heading-aware chunker for Markdown support policies.

Strategy:
  1. Parse front matter (doc_id, title, tiers, doc_type) -> chunk metadata.
  2. Split on headings so a chunk never mixes two policy sections.
  3. Window long sections by paragraph (~max_tokens) with a small paragraph overlap.
  4. Prefix each chunk with a "Title > Section" header so the embedding carries its context.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")


@lru_cache
def _encoder():
    try:
        import tiktoken

        return tiktoken.get_encoding("cl100k_base")  # same tokenizer as text-embedding-3-*
    except Exception:  # noqa: BLE001 - offline build: fall back to a ~4 chars/token estimate
        return None


def count_tokens(text: str) -> int:
    enc = _encoder()
    return len(enc.encode(text)) if enc else max(1, len(text) // 4)


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_id: str
    title: str
    section: str
    tiers: tuple[str, ...]
    doc_type: str
    content: str
    token_count: int


def parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    _, raw, body = text.split("---", 2)
    meta: dict[str, str] = {}
    for line in raw.strip().splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip()] = value.strip()
    return meta, body.lstrip("\n")


def split_sections(body: str, title: str) -> list[tuple[str, str]]:
    """Return (section_path, text) pairs, splitting at every heading."""
    sections: list[tuple[str, str]] = []
    stack: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        text = "\n".join(buffer).strip()
        if text:
            sections.append((" > ".join(stack) or title, text))
        buffer.clear()

    for line in body.splitlines():
        match = HEADING_RE.match(line)
        if match:
            flush()
            level = len(match.group(1))
            if level == 1:
                stack = []  # H1 is the document title; already in metadata.
                continue
            stack = stack[: level - 2] + [match.group(2).strip()]
        else:
            buffer.append(line)
    flush()
    return sections


def window_paragraphs(
    paragraphs: list[str], max_tokens: int, overlap_tokens: int, counter: Callable[[str], int]
) -> list[str]:
    windows: list[str] = []
    current: list[str] = []
    size = 0
    for para in paragraphs:
        t = counter(para)
        if current and size + t > max_tokens:
            windows.append("\n\n".join(current))
            # Carry trailing paragraphs forward as overlap.
            carry: list[str] = []
            carry_size = 0
            for prev in reversed(current):
                pt = counter(prev)
                if carry_size + pt > overlap_tokens:
                    break
                carry.insert(0, prev)
                carry_size += pt
            current, size = carry, carry_size
        current.append(para)
        size += t
    if current:
        windows.append("\n\n".join(current))
    return windows


def chunk_document(
    text: str,
    fallback_id: str,
    max_tokens: int = 400,
    overlap_tokens: int = 60,
    counter: Callable[[str], int] = count_tokens,
) -> list[Chunk]:
    meta, body = parse_front_matter(text)
    doc_id = meta.get("doc_id", fallback_id)
    title = meta.get("title", doc_id)
    tiers = tuple(t.strip() for t in meta.get("tiers", "all").split(",") if t.strip())
    doc_type = meta.get("doc_type", "policy")

    chunks: list[Chunk] = []
    for section, section_text in split_sections(body, title):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", section_text) if p.strip()]
        for window in window_paragraphs(paragraphs, max_tokens, overlap_tokens, counter):
            content = f"{title} > {section}\n\n{window}"
            chunks.append(Chunk(
                id=f"{doc_id}#{len(chunks)}", doc_id=doc_id, title=title, section=section,
                tiers=tiers, doc_type=doc_type, content=content, token_count=counter(content),
            ))
    return chunks
