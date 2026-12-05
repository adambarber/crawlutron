from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from crawlutron.models.quota_count import QuotaCount


class CallerKey(BaseModel):
    """An inbound caller key record: the stored hash, label, and quotas.

    A validated quota is a non-negative int (never a bool); 0 is the no-cap
    sentinel, and every reader receives a row that built cleanly or no row at all.
    """

    model_config = ConfigDict(extra="forbid")

    key_id: str
    label: str = ""
    # Credential-equivalent to previous_hash: neither one renders in repr().
    key_hash: str = Field(repr=False)
    max_pages: QuotaCount = 0
    max_concurrency: QuotaCount = 0
    created_at: float = 0.0
    previous_hash: Annotated[str, Field(repr=False)] = ""
    previous_rotated_at: float = 0.0
