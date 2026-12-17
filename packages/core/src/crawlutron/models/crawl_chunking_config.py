"""Policy-only chunking configuration: the presence of this block enables chunks."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class CrawlChunkingConfig(BaseModel):
    """Chunking strategy selection; size ceilings are service constants, not knobs."""

    model_config = ConfigDict(extra="forbid")
    strategy: Annotated[
        Literal["heading_path"],
        Field(
            description="Chunking strategy. Only heading_path ships now: split extracted markdown "
            "on ATX headings and return stable chunk ids with exact markdown char offsets. "
            "Token and chunk-count ceilings are service constants, not caller knobs.",
        ),
    ] = "heading_path"
