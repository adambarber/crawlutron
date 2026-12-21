"""Prospective explain request: one URL plus the forecast's optional inputs."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from crawlutron.models.quota_count import QuotaCount
from crawlutron.vocabulary.limits import MAX_EXPLAIN_FORECAST_PAGES
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl


def _scope_must_parse(value: str | None) -> str | None:
    if value is None:
        return None
    candidate = value.strip()
    if not candidate:
        raise ValueError("scope must not be empty: omit it for an unscoped forecast")
    try:
        _ = NormalizedUrl(candidate, policy=HostPolicy.unrestricted())
    except ValueError as error:
        raise ValueError(f"scope must be an absolute http(s) URL: {error}") from error
    return candidate


class ExplainRequest(BaseModel):
    """One URL asked of the prospective explain door."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., description="The raw URL to explain.")
    check_robots: Annotated[
        bool,
        Field(description="Opt-in robots.txt check; the only I/O path this endpoint has."),
    ] = False
    scope: Annotated[
        str | None,
        Field(description="Optional crawl scope URL the candidate must fall under."),
        AfterValidator(_scope_must_parse),
    ] = None
    max_pages: Annotated[
        QuotaCount,
        Field(le=MAX_EXPLAIN_FORECAST_PAGES, description="Forecast page cap; 0 means unbounded."),
    ] = 0
    occupied_pages: Annotated[
        QuotaCount,
        Field(le=MAX_EXPLAIN_FORECAST_PAGES, description="Pages already admitted before this candidate."),
    ] = 0


__all__ = ["ExplainRequest"]
