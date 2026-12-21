"""Retrospective explain response: per-page forensics, caps, pagination."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from crawlutron.models.admit_response import AdmitReason
from crawlutron.models.crawl_status import CrawlStatus
from crawlutron.models.crawl_strategy import CrawlStrategy
from crawlutron.models.policy_manifest import PolicyManifest, PolicyRule
from crawlutron.vocabulary.taxonomy import CrawlClassification
from crawlutron_admit import IdleReason
from safe_url.address_class import AddressClass


class ExplainPageAdmission(BaseModel):
    """One page's recorded admission result, projected from stored evidence."""

    model_config = ConfigDict(extra="allow")

    admitted: bool = Field(description="Whether the page was admitted for fetch.")
    classification: Annotated[
        AdmitReason | IdleReason | CrawlClassification | None,
        Field(description="The recorded admission refusal classification, when refused."),
    ] = None
    rule: Annotated[
        PolicyRule | None,
        Field(description="The recorded policy rule that fired, when one is known."),
    ] = None


class ExplainAttempt(BaseModel):
    """One stored strategy attempt with its timing and redacted pin class."""

    model_config = ConfigDict(extra="allow")

    strategy: Annotated[
        CrawlStrategy | None,
        Field(description="Strategy attempted, or null when none was."),
    ] = None
    status: CrawlStatus = Field(description="Attempt status.")
    classification: CrawlClassification = Field(description="Attempt classification.")
    http_status: Annotated[int | None, Field(description="HTTP status observed, when known.")] = None
    content_type: Annotated[str | None, Field(description="Observed content type, when known.")] = None
    elapsed_ms: int = Field(description="Attempt elapsed time in milliseconds.")
    error: Annotated[str | None, Field(description="Stable error code, when any.")] = None
    address_class: AddressClass = Field(
        description="Redacted address class of the target; raw pinned IPs stay server-side."
    )


class ExplainPage(BaseModel):
    """One page's retrospective forensics projection."""

    model_config = ConfigDict(extra="allow")

    original_url: str = Field(description="Caller-provided URL before normalization.")
    normalized_url: Annotated[str | None, Field(description="Normalized URL, when admitted.")] = None
    final_url: Annotated[str | None, Field(description="Final URL after redirects, when known.")] = None
    status: CrawlStatus = Field(description="Final page status.")
    classification: CrawlClassification = Field(description="Final page classification.")
    address_class: AddressClass = Field(description="Redacted address class of the page target.")
    admission: ExplainPageAdmission = Field(description="Recorded admission result for this page.")
    attempts: list[ExplainAttempt] = Field(description="Fetch attempts in stored order.")
    extraction_ms: Annotated[
        int | None,
        Field(description="Recorded extraction duration in milliseconds, when observed."),
    ] = None


class ExplainCaps(BaseModel):
    """The stored run's page-cap accounting."""

    model_config = ConfigDict(extra="allow")

    recorded: bool = Field(description="Whether job-row cap accounting was available.")
    max_pages: Annotated[int | None, Field(description="Effective max_pages limit, when recorded.")] = None
    max_depth: Annotated[int | None, Field(description="Effective max_depth limit, when recorded.")] = None
    max_discovered_links: Annotated[
        int | None,
        Field(description="Effective max_discovered_links limit, when recorded."),
    ] = None
    total_discovered: Annotated[
        int | None, Field(description="Pages counted as discovered, when the run recorded it.")
    ] = None
    total_crawled: Annotated[
        int | None, Field(description="Pages counted as crawled, when the run recorded it.")
    ] = None
    total_failed: Annotated[
        int | None, Field(description="Pages counted as failed, when the run recorded it.")
    ] = None
    cap_truncated: Annotated[
        bool | None, Field(description="Whether the page cap truncated work, when recorded.")
    ] = None
    cap_frontier: Annotated[
        bool | None, Field(description="Whether the frontier ceiling stopped work, when recorded.")
    ] = None
    cap_overcommitted: Annotated[
        int | None, Field(description="Already-admitted work preserved past the cap, when recorded.")
    ] = None


class ExplainRunResponse(BaseModel):
    """One bounded retrospective explain page."""

    model_config = ConfigDict(extra="allow")

    request_id: str = Field(description="Request identifier the stored crawl was recorded under.")
    total_pages: int = Field(description="Total stored page records in the run.")
    offset: int = Field(description="Pages skipped before this response page.")
    limit: int = Field(description="Page size cap applied to this response.")
    next_offset: Annotated[
        int | None,
        Field(description="Continuation offset when more pages remain; null at the end."),
    ] = None
    pages: list[ExplainPage] = Field(description="The requested page slice of stored pages.")
    caps: ExplainCaps = Field(description="Stored run cap accounting.")
    policy_manifest: Annotated[
        PolicyManifest | None,
        Field(description="Bounded rule-level policy decisions recorded with the crawl, when present."),
    ] = None


__all__ = [
    "ExplainAttempt",
    "ExplainCaps",
    "ExplainPage",
    "ExplainPageAdmission",
    "ExplainRunResponse",
]
