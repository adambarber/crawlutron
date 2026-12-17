"""Wire projection of one RAG chunk."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field


class ContentChunkResponse(BaseModel):
    """One heading-scoped markdown chunk with exact offsets and a stable id."""

    chunk_id: Annotated[
        str,
        Field(description="Stable content-addressed id: sha256(url, heading_path, content_hash)."),
    ]
    heading_path: Annotated[
        list[str],
        Field(description="ATX heading ancestry, outermost first; empty for the preamble."),
    ]
    text: Annotated[
        str,
        Field(description="Exact markdown slice; equals markdown[start:end] at char_offsets."),
    ]
    char_offsets: Annotated[
        dict[str, int],
        Field(description="Character offsets into this result's markdown: {start, end}."),
    ]
    token_count: Annotated[
        int,
        Field(ge=0, description="Approximate whitespace+punctuation token count, not a tokenizer."),
    ]
    content_hash: Annotated[
        str,
        Field(description="Content fingerprint of this chunk's text, shared with delta accounting."),
    ]
    chunk_ordinal: Annotated[
        int,
        Field(ge=0, description="Zero-based position of this chunk in the returned chunks list."),
    ]
