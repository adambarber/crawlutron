from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CrawlResultRequest(BaseModel):
    """Request body for the stored-crawl read tools (MCP ``read_crawl_result`` /
    ``read_crawl_trace``), mirroring the GET path parameter of the REST replay doors."""

    # A mistyped ``request_id`` is a caller reading a record they never named, so
    # an unknown key is refused at the model edge rather than dropped.
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(..., min_length=1, description="Request identifier of the stored crawl.")
