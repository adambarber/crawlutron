from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from crawlutron.models.quota_count import QuotaCount
from crawlutron.vocabulary.limits import DEFAULT_MAX_PAGES


class KeyCreateRequest(BaseModel):
    """The caller-supplied body for issuing a key: a label plus quotas."""

    model_config = ConfigDict(extra="forbid")

    label: Annotated[str, Field(min_length=1, max_length=128)]

    @field_validator("label")
    @classmethod
    def _strip_label(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 128:
            raise ValueError("key label must be 1..128 characters")
        return value

    # The keys door is where "omitted" exists: materialise the default here so a
    # stored 0 unambiguously means unbounded and no door rewrites a quota.
    max_pages: QuotaCount = DEFAULT_MAX_PAGES
    max_concurrency: QuotaCount = 0
