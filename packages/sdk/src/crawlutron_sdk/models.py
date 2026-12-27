"""SDK-owned pydantic v2 wire mirrors of the service contract: request models forbid extra fields
(WatchCreateRequest allows), responses tolerate them. The SDK never imports crawlutron and is shape-pinned
against the served OpenAPI -- drift reds.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from crawlutron_sdk.generated_taxonomies import WatchOutcome
from crawlutron_sdk.numeric import _refuse_boolean_numeric

_PolicyFileSha = Annotated[
    str | None,
    Field(exclude_if=lambda v: v is None, description="Loaded policy file SHA-256."),
]

#: Wire bounds mirrored from the service models. The SDK must not import the service,
#: so the numbers are restated here and held in lockstep by the constraint-parity gate.
_MAX_URLS_PER_REQUEST = 500
_MAX_VALIDATORS_PER_REQUEST = 64
_MAX_WEBHOOK_URL_CHARS = 2048
_MAX_SEARCH_QUERY_CHARS = 500


class _UrlSource(BaseModel):
    """Shared exactly-one-of url/urls base for request models."""

    url: str | None = None
    urls: Annotated[list[str] | None, Field(max_length=_MAX_URLS_PER_REQUEST)] = None

    @model_validator(mode="after")
    def _require_exactly_one_url_source(self) -> _UrlSource:
        has_url = self.url is not None
        has_urls = self.urls is not None
        if has_url == has_urls:
            raise ValueError("supply exactly one of 'url' or 'urls'")
        if has_urls and not self.urls:
            raise ValueError("'urls' must contain at least one URL")
        return self


class CrawlRequest(_UrlSource):
    """Request body for ``POST /v1/crawl`` (one URL source plus a policy)."""

    model_config = ConfigDict(extra="forbid")

    policy: dict[str, object] = Field(
        default_factory=dict,
        description="Resolved caller-provided policy/execution plan.",
    )
    validators: dict[str, object] = Field(
        default_factory=dict,
        description="Optional map of submitted URL -> cached validators.",
        max_length=_MAX_VALIDATORS_PER_REQUEST,
    )
    async_mode: bool = Field(
        default=False,
        description="When true, accept immediately (202) and run in the background.",
    )
    webhook_url: Annotated[
        str | None,
        Field(max_length=_MAX_WEBHOOK_URL_CHARS, description="Optional callback URL (https:// required)."),
    ] = None
    output_format: Annotated[
        Literal["json", "jsonl", "ndjson", "markdown", "csv"] | None,
        Field(description="Output format; json is the default."),
    ] = None
    changed_since: Annotated[
        float | None,
        Field(
            ge=0,
            allow_inf_nan=False,
            description="Epoch seconds; when set, the caller requests delta classification relative to "
            "that time.",
        ),
        BeforeValidator(_refuse_boolean_numeric),
    ] = None
    baseline_request_id: Annotated[
        str | None,
        Field(
            description="Prior crawl/job/watch request id to use as the delta baseline.",
        ),
    ] = None


class CrawlResponse(BaseModel):
    """The unified crawl response envelope (200 from ``POST /v1/crawl``)."""

    model_config = ConfigDict(extra="allow")

    request_id: str
    submitted_count: int
    policy_schema_version: str
    policy_file_sha256: _PolicyFileSha = None
    success: bool
    results: list[dict[str, object]] = Field(default_factory=list)
    delta_summary: Annotated[
        dict[str, object] | None,
        Field(
            description="Per-result delta accounting, populated when delta crawl mode is requested. "
            "Carries degraded_baseline=true when the baseline row was missing/expired/foreign, so "
            "freshness-classified results are distinguishable from baseline-lost ones.",
        ),
    ] = None
    policy_manifest: Annotated[
        dict[str, object] | None,
        Field(
            description="Bounded rule-level policy decisions recorded during the crawl; "
            "additive on legacy records."
        ),
    ] = None
    delivery_failures: list[int] = Field(default_factory=list)


class CrawlAccepted(BaseModel):
    """The async-accepted body (202 from ``POST /v1/crawl``)."""

    model_config = ConfigDict(extra="allow")

    status: str
    request_id: str
    status_url: str
    webhook_url: Annotated[str | None, Field(default=None)] = None


class AdmitRequest(BaseModel):
    """Request body for ``POST /v1/admit`` (one URL to judge pre-flight)."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., description="The raw URL to admit or refuse.")
    check_robots: bool = Field(
        default=False,
        description="Opt-in robots.txt check (the only I/O path).",
    )


class AdmitResponse(BaseModel):
    """The admission verdict with the per-check reason table."""

    model_config = ConfigDict(extra="allow")

    admitted: bool
    classification: Annotated[
        Literal[
            "invalid_url",
            "unsupported_scheme",
            "userinfo_refused",
            "ipvfuture_refused",
            "invalid_port",
            "invalid_idn_host",
            "host_denied",
            "host_not_allowed",
            "private_network_target",
            "port_denied",
            "port_not_allowed",
            "robots_disallowed",
        ]
        | None,
        Field(default=None),
    ] = None
    canonical_url: Annotated[str | None, Field(default=None)] = None
    checks: dict[str, str | None] = Field(default_factory=dict)
    check_states: dict[str, str] = Field(default_factory=dict)
    robots_truncated: bool | None = None


class ExplainResponse(BaseModel):
    """Prospective explain answer (200 from ``GET /v1/explain``)."""

    model_config = ConfigDict(extra="allow")

    url: str
    canonical_url: str | None = None
    would_fetch: bool
    refusal: dict[str, object] | None = None
    checks: list[dict[str, object]]
    strategy_forecast: dict[str, object]


class ExplainRunResponse(BaseModel):
    """Retrospective explain page (200 from ``GET /v1/explain/{request_id}``)."""

    model_config = ConfigDict(extra="allow")

    request_id: str
    total_pages: int
    offset: int
    limit: int
    next_offset: int | None = None
    pages: list[dict[str, object]]
    caps: dict[str, object]
    policy_manifest: dict[str, object] | None = None


class MapRequest(BaseModel):
    """Request body for ``POST /v1/map`` (discover a root URL's frontier)."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., description="Root public HTTP(S) URL to map.")
    policy: dict[str, object] = Field(
        default_factory=dict,
        description="Optional crawl policy for the mapping crawl.",
    )


class SiteMapResponse(BaseModel):
    """The de-duplicated URL frontier for a mapping crawl (200 from ``POST /v1/map``)."""

    model_config = ConfigDict(extra="allow")

    url: str | None = None
    links: list[str] = Field(default_factory=list)
    sitemaps: list[str] = Field(default_factory=list)
    feeds: list[str] = Field(default_factory=list)
    all_urls: list[str] = Field(default_factory=list)
    policy_manifest: dict[str, object] | None = None


class RenderRequest(_UrlSource):
    """Request body for ``POST /v1/render`` (backward-compatible browser render)."""

    model_config = ConfigDict(extra="forbid")

    options: dict[str, object] | None = None


class JobCreateRequest(BaseModel):
    """Request body for ``POST /v1/jobs`` (resumable whole-site crawl job)."""

    model_config = ConfigDict(extra="forbid")

    root_url: str = Field(..., description="Root public HTTP(S) URL; stored canonically at depth 0.")
    policy: dict[str, object] = Field(
        default_factory=dict,
        description="Crawl policy (strategies, limits, scope, extraction).",
    )


class JobCreateResponse(BaseModel):
    """Response from creating a crawl job."""

    model_config = ConfigDict(extra="allow")

    job_id: str
    status: str
    root_url: str
    created_at: float


class JobStatusResponse(BaseModel):
    """Status of a crawl job."""

    model_config = ConfigDict(extra="allow")

    job_id: str
    root_url: str
    owner: str = ""
    status: str
    kind: str
    created_at: float
    updated_at: float
    frontier_size: int
    visited_size: int
    results_count: int
    cap_truncated: bool = False
    stats: dict[str, int] = Field(default_factory=dict)
    error: Annotated[str | None, Field(default=None)] = None
    policy_manifest: dict[str, object] | None = None


class JobListResponse(BaseModel):
    """A page of crawl jobs for the caller, with the caller's total row count."""

    model_config = ConfigDict(extra="allow")

    jobs: list[JobStatusResponse] = Field(default_factory=list)
    total: int = 0


class JobControlRequest(BaseModel):
    """Control a crawl job (pause/resume/cancel)."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["pause", "resume", "cancel"] = Field(..., description="One of: pause, resume, cancel.")


class JobDeletedResponse(BaseModel):
    """The delete outcome as a typed body."""

    model_config = ConfigDict(extra="allow")

    deleted: bool
    job_id: str


class SearchRequest(BaseModel):
    """Request body for ``POST /v1/search`` (web search query)."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=_MAX_SEARCH_QUERY_CHARS, description="Web search query.")
    limit: Annotated[
        int | None,
        Field(
            ge=1,
            le=100,
            description="Maximum results to return; the server clamps this to its "
            "own engine ceiling (the server constant governs the number).",
        ),
        BeforeValidator(_refuse_boolean_numeric),
    ] = None


class SearchResultItem(BaseModel):
    """One SERP-style search result."""

    model_config = ConfigDict(extra="allow")

    url: str
    title: str
    description: str = ""


class SearchResponse(BaseModel):
    """Response for ``POST /v1/search``."""

    model_config = ConfigDict(extra="allow")

    success: bool = True
    query: str
    provider: str
    limit: int
    data: list[SearchResultItem] = Field(default_factory=list)


class WatchCreateRequest(BaseModel):
    """A watch registration (POST /v1/watches)."""

    model_config = ConfigDict(extra="allow")

    url: str = Field(..., description="Public HTTP(S) URL to revalidate.")
    interval_seconds: Annotated[
        int,
        Field(gt=0, description="Seconds between revalidation checks."),
        BeforeValidator(_refuse_boolean_numeric),
    ]
    webhook_url: Annotated[
        str | None,
        Field(default=None, max_length=_MAX_WEBHOOK_URL_CHARS),
    ] = None


class WatchState(BaseModel):
    """One row of the watches table, as shared on the wire."""

    model_config = ConfigDict(extra="allow")

    watch_id: str
    owner: str = ""
    url: str
    webhook_url: Annotated[str | None, Field(default=None)] = None
    interval_seconds: int = Field(..., gt=0)
    status: Literal["active", "deactivated"] = "active"
    validators: dict[str, object] = Field(default_factory=dict)
    next_check_at: float
    last_checked_at: Annotated[float | None, Field(default=None)] = None
    last_outcome: Annotated[WatchOutcome | None, Field(default=None)] = None
    last_changed_at: Annotated[float | None, Field(default=None)] = None
    consecutive_failures: int = Field(default=0, ge=0)
    # Webhook re-admissions the sweep refused: refused destinations, not check failures.
    webhook_refusals: int = Field(default=0, ge=0)
    created_at: float
    updated_at: float


class WatchListResponse(BaseModel):
    """Every registered watch, each with the state of its last check."""

    model_config = ConfigDict(extra="allow")

    watches: list[WatchState] = Field(default_factory=list)


class CapabilitiesResponse(BaseModel):
    """The /v1/capabilities discovery payload."""

    model_config = ConfigDict(extra="allow")

    service: str
    version: str
    policy_schema_version: str
    policy_file_sha256: _PolicyFileSha = None
    supported_strategies: list[str] = Field(default_factory=list)
    supported_extractions: list[str] = Field(default_factory=list)
    supported_classifications: list[str] = Field(default_factory=list)
    output_fields: list[str] = Field(default_factory=list)
    default_limits: dict[str, object] = Field(default_factory=dict)
    features: dict[str, bool] = Field(default_factory=dict)
    auth: dict[str, str] = Field(default_factory=dict)
    crawl_timing: dict[str, object] = Field(default_factory=dict)
    search: dict[str, object] = Field(default_factory=dict)
    mcp: dict[str, object] = Field(default_factory=dict)
    openapi_url: str = ""
    swagger_ui_url: str = ""


class AgentHintsResponse(BaseModel):
    """The /v1/agent-hints guidance payload."""

    model_config = ConfigDict(extra="allow")

    service: str
    strategies: dict[str, str] = Field(default_factory=dict)
    extractions: dict[str, str] = Field(default_factory=dict)
    guidance: list[str] = Field(default_factory=list)
    example_policies: dict[str, object] = Field(default_factory=dict)


class HostPolicySuggestion(BaseModel):
    """One host's candidate rule, with the evidence that proposed it."""

    model_config = ConfigDict(extra="allow")

    host: str
    rule: str
    blocked_attempts: int
    observed_attempts: int
    classifications: list[str] = Field(default_factory=list)
    signatures: list[str] = Field(default_factory=list)
    evidence: list[dict[str, object]] = Field(default_factory=list)
    rationale: str


class PolicySuggestionsResponse(BaseModel):
    """Candidate host policy rules drawn from retained crawl records."""

    model_config = ConfigDict(extra="allow")

    records_examined: int
    records_skipped: int = 0
    suggestions: list[HostPolicySuggestion] = Field(default_factory=list)


class HealthResponse(BaseModel):
    """The /health liveness response."""

    model_config = ConfigDict(extra="allow")

    status: str = "ok"


class ReadinessResponse(BaseModel):
    """The /ready crawl-capacity response."""

    model_config = ConfigDict(extra="allow")

    status: str
    active_requests: int
    max_active_requests: int
    saturated: bool


class ErrorEnvelope(BaseModel):
    """The service error envelope: {code, message, details}."""

    model_config = ConfigDict(extra="allow")

    code: str
    message: str
    details: dict[str, object] = Field(default_factory=dict)


# Derived, never restated: a hand-kept copy of this roster is a second source for a
# surface the facade already publishes, and the two drift apart in silence (#2221).
__all__ = sorted(
    name
    for name, value in vars().items()
    if isinstance(value, type) and value.__module__ == __name__ and not name.startswith("_")
)
