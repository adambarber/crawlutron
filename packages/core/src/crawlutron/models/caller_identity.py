from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from crawlutron.models.quota_count import QuotaCount
from crawlutron.vocabulary.limits import DEFAULT_MAX_PAGES

# Anonymous is a first-class bounded identity (capability defaults).
DEFAULT_ANONYMOUS_MAX_PAGES = DEFAULT_MAX_PAGES
DEFAULT_ANONYMOUS_MAX_CONCURRENCY = 4


class CallerIdentity(BaseModel):
    """Who a request crawls as: a verified key or the anonymous caller.

    A validated quota is a non-negative int (never a bool); 0 is the no-cap
    sentinel, and the keys door materialises an omitted quota into the row.
    """

    model_config = ConfigDict(extra="forbid")

    caller_id: str = ""
    authenticated: bool = False
    # Validation rejects a negative; model_copy/model_construct bypass it,
    # so a reader refuses a carried negative instead of reading it as unbounded.
    max_pages: QuotaCount = DEFAULT_ANONYMOUS_MAX_PAGES
    max_concurrency: QuotaCount = DEFAULT_ANONYMOUS_MAX_CONCURRENCY
