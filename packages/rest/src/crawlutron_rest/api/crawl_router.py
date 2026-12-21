"""``/v1/crawl`` URL→handler mapping.

Pure router: binds :func:`crawlutron_rest.api.crawl_endpoint.crawl` and
``get_crawl_result`` to their paths; handler implementations live in the endpoint module.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Body, Depends, Header, Request
from fastapi.responses import Response

from crawlutron.models.crawl_accepted import CrawlAccepted
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.error_response import ErrorResponse
from crawlutron.models.trace_response import TraceResponse
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.service.policy_defaults import BROWSER_FALLBACK_POLICY, DOCUMENT_EXTRACTION_POLICY
from crawlutron.service.request_identity import IDEMPOTENCY_HEADER, MAX_TOKEN_LENGTH
from crawlutron.vocabulary.limits import LARGE_CRAWL_GUIDANCE
from crawlutron_rest.api.caller_auth import quota_denials
from crawlutron_rest.api.crawl_endpoint import crawl as crawl_handler
from crawlutron_rest.api.crawl_endpoint import get_crawl_result as get_crawl_result_handler
from crawlutron_rest.api.crawl_endpoint import get_crawl_trace as get_crawl_trace_handler
from crawlutron_rest.api.dependencies import (
    AdmissionDep,
    CallerDep,
    TrackerDep,
    get_job_store,
    get_result_store,
    get_settings,
    get_shutdown_event,
    get_spill_store,
)
from crawlutron_rest.api.route_layer import guarded_router

router = guarded_router(tags=["Crawler"])


#: The two replay reads (result and trace) share one response surface: the async-202
#: and gone-404 states both projections report. The 401 comes from the router.
_REPLAY_RESPONSES: dict[int | str, dict[str, object]] = {
    202: {"model": ErrorResponse, "description": "The crawl is still running."},
    404: {"model": ErrorResponse, "description": "The stored crawl record is gone."},
}


@router.post(
    "/v1/crawl",
    response_model=None,
    summary="Execute a policy-driven crawl",
    description=(
        "Policy is the caller-controlled execution plan for one URL or a batch of URLs. "
        "Use policy.strategies to choose the ordered fallback chain; strategies run in order, the service "
        "records "
        "every attempted strategy, and fallback stops at the first successful content result. Available "
        "strategy "
        "options (fetch strategies, tried in order) are HTTP_DECLARED_CRAWLER for transparent direct HTTP, "
        "HTTP_CFFI_IMPERSONATE for TLS-fingerprint-impersonated HTTP via curl_cffi with browser-like "
        "headers, "
        "BROWSER_HEADLESS for headless Firefox rendering via Camoufox, and BROWSER_HEADED_WARMED for headed "
        "Firefox "
        "with warmup URLs. How retrieved content is parsed is controlled separately by policy.extraction "
        "(full or document); extraction is orthogonal to the fetch strategy. "
        "Markdown is opt-in: set policy.browser_profile.include_markdown to true and the LLM-friendly "
        "condensed Markdown is returned beside the extracted text; the default is false, so a default "
        "crawl returns markdown as null. "
        "Use policy.limits for timeout_seconds, max_retries, challenge_wait_seconds, "
        "max_discovered_links, and the recursion bounds max_depth and max_pages; omit limits to use defaults "
        "from "
        "/v1/capabilities. "
        + LARGE_CRAWL_GUIDANCE
        + " Within a request the service never crawls the same page twice: submitted URLs are deduped by "
        "canonical page "
        "identity, and fetches are reused within the content-cache TTL. Use request_profile for "
        "direct HTTP compatibility options such as user_agent_family, accept_language, fetch metadata, and "
        "benign "
        "per-host cookies. Use browser_profile for browser state, viewport, and resource_mode. Use discovery "
        "for "
        "robots, sitemaps, and feeds diagnostics. The service records per-URL provenance, selected strategy, "
        "raw "
        "evidence, classification evidence, quality score, bounded discovered links, diagnostics.frames for "
        "legacy frameset/iframe URLs, diagnostics.forms for form metadata without submitting forms, and "
        "stable "
        "error details. It reports discovered links and recursively follows eligible links within the "
        "configured "
        "depth and page bounds; callers must preserve form/search state before enqueueing pagination URLs "
        "themselves. It classifies denial/challenge outcomes without "
        "CAPTCHA solving, proxy or identity rotation, credential injection, or bypass behavior. "
        "For async acceptance (async_mode or webhook_url), send an Idempotency-Key header to make "
        "a retry of the same token and payload return the original 202 and status_url."
    ),
    responses={
        **quota_denials(),
        200: {"model": UnifiedCrawlResponse, "description": "Successful crawl results (JSON output format)."},
        202: {
            "model": CrawlAccepted,
            "description": "Accepted for async delivery (async_mode or webhook_url); check status_url.",
        },
        422: {"model": ErrorResponse, "description": "Invalid crawl request or unsupported output format."},
    },
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "examples": {
                        "browser_fallback": {
                            "summary": "Direct HTTP with browser fallback",
                            "value": {
                                "url": "https://records.example.gov/search?q=permit",
                                "policy": BROWSER_FALLBACK_POLICY,
                            },
                        },
                        "document_extraction": {
                            "summary": "Document extraction policy",
                            "value": {
                                "urls": ["https://records.example.gov/agenda.pdf"],
                                "policy": DOCUMENT_EXTRACTION_POLICY,
                            },
                        },
                    }
                }
            }
        }
    },
)
async def crawl(
    request: Request,
    caller: CallerDep,
    tracker: TrackerDep,
    admission: AdmissionDep,
    payload: CrawlRequest = Body(
        ...,
        examples=[
            {
                "url": "https://records.example.gov/search?q=permit",
                "policy": BROWSER_FALLBACK_POLICY,
            }
        ],
    ),
    settings=Depends(get_settings),
    job_store=Depends(get_job_store),
    result_store=Depends(get_result_store),
    spill_store=Depends(get_spill_store),
    shutdown_event=Depends(get_shutdown_event),
    token: Annotated[str | None, Header(alias=IDEMPOTENCY_HEADER, max_length=MAX_TOKEN_LENGTH)] = None,
):
    loaded = request.app.state.configuration.policy_file
    return await crawl_handler(
        payload,
        settings=settings,
        policy_file_sha256=None if loaded is None else loaded.sha256,
        job_store=job_store,
        result_store=result_store,
        spill_store=spill_store,
        shutdown_event=shutdown_event,
        request=request,
        caller=caller,
        concurrency_tracker=tracker,
        admission=admission,
    )


@router.get(
    "/v1/crawl/{request_id}",
    response_model=UnifiedCrawlResponse,
    summary="Retrieve a completed crawl response",
    description=(
        "Return the stored UnifiedCrawlResponse for a previously completed "
        "/v1/crawl request (see status_url in the 202 webhook response). "
        "For async single-shot jobs, reads from the durable job store. "
        "Results are retained for CRAWLUTRON_RESULT_TTL_SECONDS "
        "(default 1h, capped at CRAWLUTRON_RESULT_MAX_ENTRIES entries)."
    ),
    responses=_REPLAY_RESPONSES,
)
async def get_crawl_result(
    request_id: str,
    caller: CallerDep,
    job_store=Depends(get_job_store),
    result_store=Depends(get_result_store),
) -> Response:
    # The handler replays the stored response model's own bytes, so the wire schema is
    # documented via response_model while the honest return is the replayed Response.
    return await get_crawl_result_handler(
        request_id, job_store=job_store, result_store=result_store, caller=caller
    )


@router.get(
    "/v1/crawl/{request_id}/trace",
    response_model=TraceResponse,
    summary="Retrieve the trace of a completed crawl",
    description=(
        "Return what each strategy attempted for every submitted URL -- its status, "
        "classification, HTTP status and elapsed time -- plus the classification "
        "evidence, and no page bodies. This is a projection of the same stored "
        "response /v1/crawl/{request_id} replays, so it reports 202 while the crawl "
        "is still running and 404 once the record is gone."
    ),
    responses=_REPLAY_RESPONSES,
)
async def get_crawl_trace(
    request_id: str,
    caller: CallerDep,
    job_store=Depends(get_job_store),
    result_store=Depends(get_result_store),
) -> TraceResponse:
    return await get_crawl_trace_handler(
        request_id, job_store=job_store, result_store=result_store, caller=caller
    )


__all__ = ["router"]
