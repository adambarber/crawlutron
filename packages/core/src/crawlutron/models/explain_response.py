"""Prospective explain response: would-fetch verdict, per-check table, forecast."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from crawlutron.models.admit_response import AdmitReason


class ExplainCheckName(StrEnum):
    """The checks a prospective explain reports, in evaluation order."""

    url_admission = "url_admission"
    host_policy = "host_policy"
    scope = "scope"
    robots = "robots"
    capacity = "capacity"
    dedupe = "dedupe"


class ExplainCheckVerdict(StrEnum):
    """One check's outcome at explain time."""

    passed = "pass"
    refused = "refused"
    not_run = "not_run"
    unknown = "unknown"


class ForecastVerdict(StrEnum):
    """One dimension's forecast when a fetch were scheduled."""

    allow = "allow"
    refuse = "refuse"
    unknown = "unknown"
    not_run = "not_run"


class ExplainExtraRefusal(StrEnum):
    """Explain-only refusal codes outside the admission constructor vocabulary."""

    scope_disallowed = "scope_disallowed"
    capacity_exceeded = "capacity_exceeded"


class ExplainRefusal(BaseModel):
    """The refusal shape a refused prospective explain carries."""

    model_config = ConfigDict(extra="allow")

    classification: AdmitReason | ExplainExtraRefusal = Field(
        description="The refusing classification or explain refusal code."
    )
    retryable: bool = Field(description="Whether another pass could plausibly succeed.")


class ExplainCheck(BaseModel):
    """One prospective check row."""

    model_config = ConfigDict(extra="allow")

    check: ExplainCheckName = Field(description="The check identity.")
    verdict: ExplainCheckVerdict = Field(description="Whether the check passed, refused, or did not run.")
    detail: str = Field(description="The exact reason or state the check reached.")
    io: Annotated[
        bool | None,
        Field(description="Whether this check performed I/O; null means none."),
    ] = None


class StrategyForecast(BaseModel):
    """Per-dimension forecast when this URL were submitted to a crawl."""

    model_config = ConfigDict(extra="allow")

    url_admission: ForecastVerdict = Field(description="URL admission forecast.")
    host_policy: ForecastVerdict = Field(description="Host policy and egress forecast.")
    scope: ForecastVerdict = Field(description="Scope forecast.")
    robots: ForecastVerdict = Field(description="Robots forecast.")
    capacity: ForecastVerdict = Field(description="Page capacity forecast.")
    dedupe: ForecastVerdict = Field(description="Dedupe forecast; unknown at query time.")


class ExplainResponse(BaseModel):
    """The prospective explain answer: would_fetch plus every check and forecast."""

    model_config = ConfigDict(extra="allow")

    url: str = Field(description="The raw URL that was explained.")
    canonical_url: Annotated[
        str | None,
        Field(description="Canonical form when the URL admitted, else null."),
    ] = None
    would_fetch: bool = Field(description="Whether the checks currently allow a fetch.")
    refusal: Annotated[
        ExplainRefusal | None,
        Field(description="The refusal shape when would_fetch is false."),
    ] = None
    checks: list[ExplainCheck] = Field(description="Per-check verdict rows in evaluation order.")
    strategy_forecast: StrategyForecast = Field(description="Strategy forecast for the six dimensions.")


__all__ = [
    "ExplainCheck",
    "ExplainCheckName",
    "ExplainCheckVerdict",
    "ExplainExtraRefusal",
    "ExplainRefusal",
    "ExplainResponse",
    "ForecastVerdict",
    "StrategyForecast",
]
