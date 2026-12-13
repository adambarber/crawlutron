from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from crawlutron.models.numeric_knob import SearchPageLimit


class SearchRequest(BaseModel):
    """Request body for ``POST /v1/search``.

    A web-search query returning SERP-style results (title, url, description) from
    the provider; the service does not crawl result URLs, callers pipe them to /v1/crawl.
    """

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=500, description="Web search query.")
    limit: SearchPageLimit = None
