"""``/v1/explain``: prospective admission forensics and retrospective run explain.
Prospective calls the shared verdict seam in admission/explain_core; retrospective
projects the owner-scoped stored crawl record.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Query, Request

from crawlutron.admission.explain_core import explain_url as evaluate_explain_url
from crawlutron.models.crawl_pending import CrawlPendingError
from crawlutron.models.error_response import ErrorResponse
from crawlutron.models.explain_request import ExplainRequest
from crawlutron.models.explain_response import ExplainResponse
from crawlutron.models.explain_run_request import ExplainRunRequest as RunRequest
from crawlutron.models.explain_run_response import ExplainRunResponse as RunResponse
from crawlutron.models.json_value import JsonValue
from crawlutron.service._admit_gate import gated_explain_url
from crawlutron.service.explain_run import explain_run_record
from crawlutron.vocabulary.limits import (
    DEFAULT_JOB_LIST_LIMIT,
    MAX_EXPLAIN_FORECAST_PAGES,
    MAX_JOB_LIST_LIMIT,
)
from crawlutron_rest.api._depends_singletons import settings_dep
from crawlutron_rest.api.caller_auth import quota_denials
from crawlutron_rest.api.dependencies import (
    CallerDep,
    JobStoreDep,
    ResultStoreDep,
    get_caller_quota,
    get_concurrency_tracker,
    get_job_store,
    get_tracking,
)
from crawlutron_rest.api.exceptions import http_error, validation_http_error
from crawlutron_rest.api.route_layer import guarded_router

router = guarded_router(tags=["Crawler"])

_RUN_RESPONSES: dict[int | str, dict[str, object]] = {
    202: {"model": ErrorResponse, "description": "The explained crawl is still running."},
    404: {"model": ErrorResponse, "description": "The explained record is gone or foreign."},
}


@router.get(
    "/v1/explain",
    response_model=ExplainResponse,
    summary="Explain a prospective URL admission decision",
    description=(
        "Judge one URL against the same admission checks a fetch would run and report "
        "would_fetch, a per-check verdict table, and a strategy forecast. URL admission, "
        "host policy, scope, and capacity are pure; check_robots=true opts into the "
        "robots.txt check (TTL-cached, metered like POST /v1/admit). Dedupe is reported "
        "as unknown at query time because callers own the frontier."
    ),
    responses={
        **quota_denials(),
        422: {"model": ErrorResponse, "description": "Malformed query parameters."},
    },
)
async def explain(
    url: Annotated[str, Query(description="The raw URL to explain.")],
    caller: CallerDep,
    request: Request,
    check_robots: Annotated[bool, Query(description="Opt-in robots.txt check (the only I/O path).")] = False,
    scope: Annotated[str | None, Query(description="Optional crawl scope URL.")] = None,
    max_pages: Annotated[
        int,
        Query(ge=0, le=MAX_EXPLAIN_FORECAST_PAGES, description="Forecast page cap; 0 means unbounded."),
    ] = 0,
    occupied_pages: Annotated[
        int,
        Query(
            ge=0, le=MAX_EXPLAIN_FORECAST_PAGES, description="Pages already admitted before this candidate."
        ),
    ] = 0,
    settings=settings_dep,
) -> ExplainResponse:
    """The pure arm is store-free; the robots arm spends one admission slot."""
    try:
        payload = ExplainRequest(
            url=url,
            check_robots=check_robots,
            scope=scope,
            max_pages=max_pages,
            occupied_pages=occupied_pages,
        )
    except ValueError as error:
        raise validation_http_error(error) from error

    def check_slot():
        return get_caller_quota(request)

    def track_caller():
        return get_tracking(request, get_job_store(request), get_concurrency_tracker(request))

    return await gated_explain_url(
        payload,
        settings=settings,
        caller=caller,
        admission=check_slot,
        tracking=track_caller,
        evaluate=evaluate_explain_url,
    )


@router.get(
    "/v1/explain/{request_id}",
    response_model=RunResponse,
    summary="Explain a stored crawl run retrospectively",
    description=(
        "Owner-scoped retrospective forensics for a stored crawl: per-page admission "
        "results, fetch attempts with timings and address classes (raw pinned IPs stay "
        "server-side), extraction_ms, final classifications, and cap accounting. "
        "Pages are size-capped with limit/offset pagination. Answers 202 while the crawl "
        "is running and 404 once the record is gone or belongs to another caller."
    ),
    responses=_RUN_RESPONSES,
)
async def explain_run(
    request_id: str,
    caller: CallerDep,
    job_store: JobStoreDep,
    result_store: ResultStoreDep,
    limit: Annotated[
        int, Query(ge=1, le=MAX_JOB_LIST_LIMIT, description="Page size of the page list.")
    ] = DEFAULT_JOB_LIST_LIMIT,
    offset: Annotated[int, Query(ge=0, description="Pages to skip before this page.")] = 0,
) -> RunResponse:
    """Project one stored crawl through the owner-scoped retrospective core."""
    try:
        payload = RunRequest(request_id=request_id, limit=limit, offset=offset)
    except ValueError as error:
        raise validation_http_error(error) from error
    try:
        return await explain_run_record(payload, job_store, result_store, caller_id=caller.caller_id)
    except CrawlPendingError as error:
        details: JsonValue = {"status": str(error.job_status)}
        message = f"Job {error.request_id} is still {error.job_status}"
        raise http_error(202, "pending", message, details) from error


__all__ = ["router"]
