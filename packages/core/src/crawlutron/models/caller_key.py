from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class CallerKey(BaseModel):
    """An inbound caller key record: the stored hash, label, and quotas.

    The secret itself is never stored; verification hashes what the caller presents.
    """

    model_config = ConfigDict(extra="ignore")

    key_id: str
    label: str = ""
    key_hash: str = Field(repr=False)
    max_pages: Annotated[int, Field(ge=0)] = 0
    max_concurrency: Annotated[int, Field(ge=0)] = 0
    created_at: float = 0.0
    previous_hash: Annotated[str, Field(repr=False)] = ""
    previous_rotated_at: float = 0.0
