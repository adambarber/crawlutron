"""The ``GET /v1/crawl/{request_id}/trace`` body."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from crawlutron.models.page_trace import PageTrace
from crawlutron.models.policy_manifest import PolicyManifest


class TraceResponse(BaseModel):
    """The stored crawl response read as a trace.

    The stored envelope's keys plus the pages' diagnostic spines, in submitted order.
    """

    request_id: str = Field(description="Request identifier the trace was recorded under.")
    results: list[PageTrace] = Field(description="One trace per submitted URL, in submitted order.")
    policy_manifest: Annotated[
        PolicyManifest | None,
        Field(description="Bounded rule-level policy decisions recorded with the crawl, when present."),
    ] = None
