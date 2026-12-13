from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from crawlutron.models.numeric_knob import NumericInt
from crawlutron.vocabulary.limits import DEFAULT_SEARCH_LIMIT, MAX_SEARCH_LIMIT


class SearchRequest(BaseModel):
    """Request body for ``POST /v1/search``.

    A web-search query returning SERP-style results (title, url, description) from
    the provider; the service does not crawl result URLs, callers pipe them to /v1/crawl.
    """

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=500, description="Web search query.")
    limit: Annotated[
        NumericInt | None,
        Field(
            ge=1,
            le=100,
            description="Maximum results to return. Defaults to the engine's "
            f"page size of {DEFAULT_SEARCH_LIMIT}, clamped to its ceiling of "
            f"{MAX_SEARCH_LIMIT}.",
        ),
    ] = None
