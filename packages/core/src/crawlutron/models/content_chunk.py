"""Internal record for one RAG chunk; mirrors the wire ``ContentChunkResponse``."""

from __future__ import annotations

from typing import TypedDict


class ContentChunk(TypedDict):
    """One heading-scoped markdown chunk with exact offsets and a stable id."""

    chunk_id: str
    heading_path: list[str]
    text: str
    char_offsets: dict[str, int]
    token_count: int
    content_hash: str
    chunk_ordinal: int
