from app.rag.chunker import chunk_document, parse_front_matter, split_sections, window_paragraphs

words = lambda s: len(s.split())  # noqa: E731  deterministic token counter for tests

DOC = """---
doc_id: demo
title: Demo Policy
tiers: plus, business
doc_type: policy
---
# Demo Policy

## Limits
Plus gets $150.

### Goodwill
Capped at $25.

## Processing
Three to five days.
"""


def test_front_matter_parsed():
    meta, body = parse_front_matter(DOC)
    assert meta["doc_id"] == "demo"
    assert body.startswith("# Demo Policy")


def test_sections_never_mix_and_keep_heading_path():
    _, body = parse_front_matter(DOC)
    sections = split_sections(body, "Demo Policy")
    assert [s for s, _ in sections] == ["Limits", "Limits > Goodwill", "Processing"]


def test_chunks_carry_metadata_and_context_header():
    chunks = chunk_document(DOC, "fallback", counter=words)
    assert {c.tiers for c in chunks} == {("plus", "business")}
    assert chunks[1].content.startswith("Demo Policy > Limits > Goodwill")
    assert [c.id for c in chunks] == ["demo#0", "demo#1", "demo#2"]


def test_windowing_splits_long_sections_with_overlap():
    paras = [f"p{i} " + "word " * 9 for i in range(6)]  # 10 words each
    windows = window_paragraphs(paras, max_tokens=30, overlap_tokens=10, counter=words)
    assert len(windows) > 1
    # last paragraph of window N is repeated at the start of window N+1
    assert windows[0].split("\n\n")[-1] == windows[1].split("\n\n")[0]
