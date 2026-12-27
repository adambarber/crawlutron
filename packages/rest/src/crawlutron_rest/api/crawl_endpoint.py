"""``/v1/crawl`` endpoint handlers (sync + async + result retrieval)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable
from typing import TYPE_CHECKING

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

from crawlutron.admission.payload_helpers import checked_payload_urls
from crawlutron.config.settings import CrawlerSettings
from crawlutron.delta import DeltaContext
from crawlutron.extraction.output_formats import serialize_results
from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.models.crawl_accepted import CrawlAccepted
from crawlutron.models.crawl_pending import CrawlPendingError
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.trace_response import TraceResponse
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.runtime.metrics import get_metrics
from crawlutron.service.caller_auth import CALLER_QUOTA_ADMISSION, CallerQuotaAdmission, Tracking
from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
from crawlutron.service.crawl_endpoint_cores import (
    delta_context_for,
    stored_response_payload,
)
from crawlutron.service.crawl_executor import execute_crawl
from crawlutron.service.effects import EffectBounds, EffectContainer, EffectOutcome, raise_for_effect_failure
from crawlutron.service.errors import AuthRefusal, DomainError, JobStateConflict, validation_refusal
from crawlutron.service.job_lifecycle import start_tracked_task
from crawlutron.service.main_helpers import crawl_tail, request_gate
from crawlutron.service.receipts import receipt_signer_for
from crawlutron.service.request_identity import IDEMPOTENCY_HEADER, derive_request_id
from crawlutron.service.webhooks import admit_webhook_target
from crawlutron.storage.ids import new_request_id
from crawlutron.storage.job_store import FrontierEntry, JobStore
from crawlutron.storage.job_store_admission import RowAdmission
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron.storage.safe_db import RowWriteRefused
from crawlutron.storage.spill_store import CrawlSpillStore
from crawlutron.vocabulary.limits import (
    MAX_HTTP_TIMEOUT_SECONDS,
    SYNC_CRAWL_EFFECT_FLOOR_SECONDS,
    SYNC_CRAWL_EFFECT_MIN_SECONDS,
)
from crawlutron_rest.api.exceptions import http_error
from safe_url.host_policy import HostPolicy

if TYPE_CHECKING:
    # Annotation-only vocabulary: the endpoint's signatures name the shared record
    # types; none of these is constructed or called at runtime here.
    from crawlutron.models.json_value import JsonValue
    from crawlutron.models.result_record import ProducerEnvelope
    from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
    from safe_url.normalized_url import NormalizedUrl

_logger = logging.getLogger(__name__)


async def await_or_client_gone[Work](
    work: Awaitable[Work], request: Request, *, poll_interval: float = 0.25
) -> Work:
    """Await the sync crawl but cancel it if the client disconnects first:
    Starlette does not cancel a handler on disconnect, so poll ``is_disconnected``
    and cancel (freeing the slot/browser); a finished crawl returns untouched.
    """
    task = asyncio.ensure_future(work)
    try:
        while True:
            if task.done():
                return await task
            if await request.is_disconnected():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise http_error(499, "client_disconnected", "Client disconnected before the crawl completed")
            await asyncio.sleep(poll_interval)
    finally:
        # Handler cancelled (uvicorn shutdown) or any exit: the crawl task must not
        # outlive this frame holding its slot for a result nobody will read.
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _crawl_rejection(error: ValueError) -> DomainError:
    """``/v1/crawl``'s refusal: the shared 422 envelope, counted as a crawl error.

    This is the gate's ``reject`` hook, so the metric is part of refusing rather
    than a line a handler can forget once the reject tail stopped being its own.
    """
    await get_metrics().observe_crawl(errors=1)
    return validation_refusal(error)


# The delta loader and the stored-payload reader moved to service.crawl_endpoint_cores
# (#849); the HTTP doors below keep their wire shapes over the shared cores.


async def crawl(
    payload: CrawlRequest,
    settings: CrawlerSettings,
    job_store: JobStore,
    result_store: CrawlResultStore,
    spill_store: CrawlSpillStore | None,
    shutdown_event: asyncio.Event,
    request: Request | None = None,
    caller: CallerIdentity | None = None,
    concurrency_tracker: CallerConcurrencyTracker | None = None,
    admission: CallerQuotaAdmission | None = None,
    policy_file_sha256: str | None = None,
) -> JSONResponse | Response | UnifiedCrawlResponse:
    """Execute a policy-driven crawl (sync or async webhook mode)."""
    port = CALLER_QUOTA_ADMISSION if admission is None else admission
    active_caller = caller if caller is not None else port.anonymous_caller()
    # One admission for both doors: sync holds a slot for the crawl's life; async
    # persists a durable job row. The whole dispatch stays under the gate.
    async with request_gate("crawl_request_rejected", logger=_logger, reject=_crawl_rejection):
        if payload.output_format:
            # Format is validated pre-branch: the async path fails unseen.
            serialize_results([], payload.output_format)
        # Batch size is gated pre-202: an oversized async batch fails unseen.
        host_policy = HostPolicy.from_settings(settings)
        checked_pairs = checked_payload_urls(payload, settings.max_batch_size, host_policy=host_policy)
        delta_context = await delta_context_for(payload, active_caller.caller_id, result_store)
        webhook_url: WebhookTarget | None = None
        if payload.webhook_url is not None:
            # One chokepoint: validate (https, SSRF) then admit before
            # admission.admit owns the caller's admit lock.
            webhook_url = await admit_webhook_target(payload.webhook_url, host_policy=host_policy)
        if webhook_url is not None and not active_caller.authenticated:
            # Same posture as watch registration (#1151): delivery is a relay.
            raise AuthRefusal(
                "invalid_api_key",
                "Unauthenticated: an API key is required to deliver crawl results to a webhook_url",
            )
        container = EffectContainer()
        return await _admitted_crawl(
            payload,
            active_caller=active_caller,
            admission=port,
            settings=settings,
            job_store=job_store,
            result_store=result_store,
            spill_store=spill_store,
            concurrency_tracker=concurrency_tracker,
            shutdown_event=shutdown_event,
            checked_pairs=checked_pairs,
            delta_context=delta_context,
            request=request,
            webhook_url=webhook_url,
            container=container,
            policy_file_sha256=policy_file_sha256,
        )


async def _admitted_crawl(
    payload: CrawlRequest,
    *,
    active_caller: CallerIdentity,
    admission: CallerQuotaAdmission,
    settings: CrawlerSettings,
    job_store,
    result_store: CrawlResultStore,
    spill_store: CrawlSpillStore | None,
    concurrency_tracker: CallerConcurrencyTracker | None,
    shutdown_event: asyncio.Event,
    checked_pairs: list[tuple[str, NormalizedUrl]],
    delta_context: DeltaContext | None,
    request: Request | None,
    webhook_url: WebhookTarget | None,
    container: EffectContainer,
    policy_file_sha256: str | None = None,
) -> JSONResponse | Response | UnifiedCrawlResponse:
    """One admission for both doors: sync holds a slot; async persists a durable job row."""
    async_door = bool(payload.async_mode or webhook_url)
    async with admission.admit(
        active_caller,
        payload.policy.limits.max_pages,
        tracking=Tracking(job_store=job_store, concurrency_tracker=concurrency_tracker),
        payload=payload,
        row_backed=async_door,
    ) as owner:
        if async_door:
            return await _accepted_async(
                payload,
                settings=settings,
                job_store=job_store,
                result_store=result_store,
                spill_store=spill_store,
                shutdown_event=shutdown_event,
                checked=checked_pairs,
                caller=active_caller,
                webhook_url=webhook_url,
                delta_context=delta_context,
                request=request,
                policy_file_sha256=policy_file_sha256,
            )
        return await _admitted_sync(
            payload,
            settings=settings,
            shutdown_event=shutdown_event,
            checked=checked_pairs,
            result_store=result_store,
            spill_store=spill_store,
            owner=owner,
            request=request,
            container=container,
            delta_context=delta_context,
            policy_file_sha256=policy_file_sha256,
        )


async def _admitted_sync(
    payload: CrawlRequest,
    *,
    settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    checked: list[tuple[str, NormalizedUrl]],
    result_store: CrawlResultStore,
    spill_store: CrawlSpillStore | None,
    owner: str,
    request: Request | None,
    container: EffectContainer,
    delta_context: DeltaContext | None,
    policy_file_sha256: str | None,
) -> JSONResponse | Response | UnifiedCrawlResponse:
    """Run the admitted sync crawl and return its response."""
    crawl_awaitable = execute_crawl(
        payload,
        settings=settings,
        shutdown_event=shutdown_event,
        url_pairs=checked,
        spill_store=spill_store,
        policy_file_sha256=policy_file_sha256,
    )
    return await _run_sync_crawl(
        payload,
        result_store=result_store,
        checked=checked,
        owner=owner,
        request=request,
        crawl_awaitable=crawl_awaitable,
        settings=settings,
        container=container,
        delta_context=delta_context,
    )


def _create_conflict(exc: RowWriteRefused) -> JobStateConflict:
    """The 409 for a create refused by the row fence, naming tombstone vs race."""
    if exc.tombstoned:
        return JobStateConflict("This Idempotency-Key belongs to a deleted crawl; retry with a new request.")
    return JobStateConflict("This Idempotency-Key is being created concurrently; retry shortly.")


def _accepted_response(request_id: str, webhook_url: WebhookTarget | None) -> JSONResponse:
    """The 202 body a fresh accept and a replayed retry both answer."""
    accepted = CrawlAccepted(
        status="accepted",
        request_id=request_id,
        status_url=f"/v1/crawl/{request_id}",
        webhook_url=None if webhook_url is None else webhook_url.redacted(),
    )
    return JSONResponse(status_code=202, content=accepted.model_dump())


async def _accepted_async(
    payload: CrawlRequest,
    *,
    settings: CrawlerSettings,
    job_store: JobStore,
    result_store: CrawlResultStore,
    spill_store: CrawlSpillStore | None,
    shutdown_event: asyncio.Event,
    checked: list[tuple[str, NormalizedUrl]],
    caller: CallerIdentity,
    webhook_url: WebhookTarget | None,
    delta_context: DeltaContext | None,
    request: Request | None = None,
    policy_file_sha256: str | None = None,
) -> JSONResponse:
    """The 202 door: persist the job row and start the runner (probe ran before admit)."""
    owner = caller.caller_id
    token = request.headers.get(IDEMPOTENCY_HEADER) if request is not None else None
    request_id = (
        derive_request_id(token, caller, payload, settings.webhook_secret) if token else new_request_id()
    )
    if token and await job_store.astatus_for_caller(request_id, owner) is not None:
        return _accepted_response(request_id, webhook_url)
    # The store's tier, not ``settings``: the row is read back with the
    # store's tier, and two tier sources drift apart the moment they differ.
    batch = [FrontierEntry(url=url, depth=0) for _, url in checked]
    try:
        await job_store.acreate_single_shot(
            request_id,
            checked[0][0],
            payload.policy,
            owner=owner,
            frontier=batch,
            admission=RowAdmission(caller.max_concurrency),
        )
    except RowWriteRefused as exc:
        raise _create_conflict(exc) from exc
    from crawlutron.service.async_crawl_runner import run_async_crawl

    start_tracked_task(
        request_id,
        lambda: run_async_crawl(
            request_id,
            payload,
            webhook_url,
            settings,
            job_store,
            result_store,
            shutdown_event,
            url_pairs=checked,
            spill_store=spill_store,
            delta_context=delta_context,
            policy_file_sha256=policy_file_sha256,
        ),
    )
    await get_metrics().observe_crawl(accepted=True, caller_id=owner)
    return _accepted_response(request_id, webhook_url)


async def _run_sync_crawl(
    payload: CrawlRequest,
    *,
    result_store: CrawlResultStore,
    checked: list[tuple[str, NormalizedUrl]],
    owner: str,
    request: Request | None,
    crawl_awaitable: Awaitable[ProducerEnvelope] | None,
    settings: CrawlerSettings,
    container: EffectContainer,
    delta_context: DeltaContext | None = None,
) -> Response | UnifiedCrawlResponse:
    """The sync door: disconnect-aware crawl, metrics, store, then the body."""
    _crawl_started = time.monotonic()
    result = await _fetch_sync_crawl(payload, container, crawl_awaitable, request, checked, settings)
    response_model = await crawl_tail(
        result,
        _crawl_started,
        event="crawl_request_completed",
        logger=_logger,
        caller_id=owner,
        delta_context=delta_context,
        chunking=payload.policy.chunking,
        result_store=result_store,
        owner=owner,
        receipt_signer=receipt_signer_for(settings),
    )
    output_format = payload.output_format
    if output_format and output_format.lower() != "json":
        if response_model.delivery_failures:
            raise DomainError(
                507,
                "result_store_refused",
                "Non-JSON output cannot represent a partial crawl delivery",
                {"delivery_failures": list(response_model.delivery_failures)},
            )
        body, media_type = serialize_results([u.model_dump() for u in response_model.results], output_format)
        return Response(content=body, media_type=media_type)
    return response_model


async def _fetch_sync_crawl(
    payload: CrawlRequest,
    container: EffectContainer,
    crawl_awaitable: Awaitable[ProducerEnvelope] | None,
    request: Request | None,
    checked: list[tuple[str, NormalizedUrl]],
    settings: CrawlerSettings,
) -> ProducerEnvelope:
    """Run the crawl under the policy-derived effect bound; a timeout is a typed 504,
    never an empty 200 envelope."""
    if crawl_awaitable is None:
        raise AssertionError("the sync door always receives a built awaitable")
    timeout_seconds = min(float(payload.policy.limits.timeout_seconds), MAX_HTTP_TIMEOUT_SECONDS)
    crawl_output: list[ProducerEnvelope] = []

    async def _crawl_op() -> None:
        if request is None:
            crawl_output.append(await crawl_awaitable)
        else:
            crawl_output.append(await await_or_client_gone(crawl_awaitable, request))

    result = await container.fetch(
        url=checked[0][1].raw,
        op=_crawl_op,
        timeout_seconds=timeout_seconds,
        caller_timeout_seconds=timeout_seconds,
        bounds=EffectBounds(
            floor_seconds=SYNC_CRAWL_EFFECT_FLOOR_SECONDS,
            min_seconds=SYNC_CRAWL_EFFECT_MIN_SECONDS,
        ),
        pass_through=(ValueError, HTTPException),
    )
    if result.outcome is EffectOutcome.TIMED_OUT:
        raise DomainError(
            504,
            "effect_timeout",
            f"sync crawl effect timed out after {timeout_seconds}s",
        )
    raise_for_effect_failure(result)
    return crawl_output[0]


# The stored-payload reader lives in service.crawl_endpoint_cores (#849); the
# replay doors map its typed refusals to the wire below.


async def _stored_payload_or_not_found(
    request_id: str,
    job_store,
    result_store,
    caller_id: str = "",
) -> JsonValue:
    """The stored payload for ``request_id``, or the mapped refusal.

    Both replay doors answer the same miss the same way, and the second copy of
    the check is a second place the message shape can drift.
    """
    try:
        payload = await stored_response_payload(request_id, job_store, result_store, caller_id)
    except CrawlPendingError as error:
        raise pending_http_error(error) from error
    if payload is None:
        # The REST wire envelope the replay doors have always answered; the MCP
        # read core raises the same typed refusal for its own door.
        raise not_found_http_error(request_id)
    return payload


def pending_http_error(error: CrawlPendingError) -> HTTPException:
    """The exact 202 pending envelope every replay-style read answers."""
    return http_error(
        202,
        "pending",
        f"Job {error.request_id} is still {error.job_status}",
        {"status": str(error.job_status)},
    )


def not_found_http_error(request_id: str) -> HTTPException:
    """The exact 404 not_found envelope every replay-style miss answers."""
    return http_error(404, "not_found", f"Unknown or expired request_id: {request_id}")


async def get_crawl_result(
    request_id: str,
    job_store,
    result_store,
    caller: CallerIdentity | None = None,
) -> Response:
    """Retrieve a completed crawl response by request_id; a replay is bytes.

    Serving the stored dump answers byte-for-byte; rebuilding would re-validate
    URL fields, and admission is the constructor's ingress job, not the cache's.
    """
    caller_id = caller.caller_id if caller is not None else ""
    return JSONResponse(
        content=await _stored_payload_or_not_found(request_id, job_store, result_store, caller_id)
    )


async def get_crawl_trace(
    request_id: str,
    job_store,
    result_store,
    caller: CallerIdentity | None = None,
) -> TraceResponse:
    """The same stored record read as a trace: attempts and evidence, no bodies.

    A projection, not a second store -- it validates off the response envelope's
    dump, so it cannot claim an attempt the response does not have.
    """
    caller_id = caller.caller_id if caller is not None else ""
    payload = await _stored_payload_or_not_found(request_id, job_store, result_store, caller_id)
    return TraceResponse.model_validate(payload)


__all__ = [
    "await_or_client_gone",
    "crawl",
    "get_crawl_result",
    "get_crawl_trace",
    "not_found_http_error",
    "pending_http_error",
]
