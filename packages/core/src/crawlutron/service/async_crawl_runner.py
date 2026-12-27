"""Background async-crawl runner for ``/v1/crawl`` webhook deliveries.

Queued when ``async_mode=True`` or a ``webhook_url`` is set: acquire the bounded
semaphore, run via :mod:`crawlutron.service.crawl_executor`, persist in both stores, POST to the webhook.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass

from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.delta import DeltaContext
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.runtime import process_state
from crawlutron.runtime.resource_budget import webhook_crawl_width
from crawlutron.service.async_crawl_publication import (
    deliver_failure_webhook,
    publish_async_crawl_success,
)
from crawlutron.service.crawl_executor import execute_crawl
from crawlutron.service.effects import EffectContainer
from crawlutron.service.job_frontier import job_batch_timeout_seconds
from crawlutron.service.job_lease_keeper import LeaseKeeper
from crawlutron.service.job_lifecycle import shielded_with_naming
from crawlutron.service.job_runner import arecord_terminal_failure
from crawlutron.service.lease_signal import RunAbort
from crawlutron.service.main_helpers import record_crawl_completion
from crawlutron.service.receipts import receipt_signer_for
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    abuild_unified_crawl_response,
)
from crawlutron.service.unified_shaping import build_unified_result
from crawlutron.storage.job_store import (
    DEFAULT_JOB_CLAIM_SECONDS,
    CrawlJobState,
    JobStatus,
    JobStore,
)
from crawlutron.storage.spill_store import CrawlSpillStore
from crawlutron.vocabulary.taxonomy import is_failure_status
from safe_url.normalized_url import NormalizedUrl
from safe_url.url_redaction import redact_urls_in_text

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _SemaphoreHolder:
    """One live semaphore with the loop that built it and the width it bounds."""

    semaphore: asyncio.Semaphore
    loop: asyncio.AbstractEventLoop | None
    width: int


def _build_async_crawl_semaphore(loop: asyncio.AbstractEventLoop | None, width: int) -> _SemaphoreHolder:
    """Build the holder for one width on one loop; the map is the only store."""
    return _SemaphoreHolder(asyncio.Semaphore(width), loop, width)


# Module-level holders, one per (loop, width): a semaphore's waiters belong to the loop
# that parked them, so another loop's holder is never evicted from under its waiters.
_SEMAPHORE_HOLDERS: dict[tuple[asyncio.AbstractEventLoop | None, int], _SemaphoreHolder] = {}


def _webhook_crawl_width(crawl_settings: CrawlerSettings | None = None) -> int:
    """Background crawl width: the knob, else the budget the held settings carry."""
    held = get_cached_settings() if crawl_settings is None else crawl_settings
    return webhook_crawl_width(held.global_concurrency)


def async_crawl_semaphore(crawl_settings: CrawlerSettings | None = None) -> asyncio.Semaphore:
    """Return the webhook-crawl semaphore for the caller's width on the running loop.

    Lazily constructed (no event-loop dependency at import), keyed by the running loop
    and the width: a width on a loop keeps its holder, so its waiters keep their slots.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    width = _webhook_crawl_width(crawl_settings)
    key = (loop, width)
    holder = _SEMAPHORE_HOLDERS.get(key)
    if holder is not None:
        return holder.semaphore
    # Prune a closed loop's holders only: they can never wake a waiter again. A live
    # loop keeps its entries (asyncio is cooperative; one loop per thread runs this whole).
    doomed = [k for k, held in _SEMAPHORE_HOLDERS.items() if held.loop is not None and held.loop.is_closed()]
    for stale in doomed:
        del _SEMAPHORE_HOLDERS[stale]
    holder = _SEMAPHORE_HOLDERS[key] = _build_async_crawl_semaphore(loop, width)
    return holder.semaphore


def _reset() -> None:
    """Drop every width's webhook-crawl semaphore holder."""
    _SEMAPHORE_HOLDERS.clear()


def _has() -> bool:
    """Whether any webhook-crawl semaphore holder is cached right now."""
    return bool(_SEMAPHORE_HOLDERS)


process_state.register(__name__, _reset, _has)


async def run_async_crawl(
    request_id: str,
    payload: CrawlRequest,
    webhook_url: WebhookTarget | None,
    crawl_settings: CrawlerSettings,
    job_store,
    result_store,
    shutdown_event: asyncio.Event,
    url_pairs: list[tuple[str, NormalizedUrl]] | None = None,
    spill_store: CrawlSpillStore | None = None,
    delta_context: DeltaContext | None = None,
    policy_file_sha256: str | None = None,
) -> None:
    """Run one background single-shot crawl; POSTs when ``webhook_url`` is set."""
    claim_token = f"async:{request_id}:{time.monotonic_ns()}"
    container = EffectContainer()
    try:
        crawled = await _crawl_under_semaphore(
            request_id,
            payload,
            crawl_settings,
            job_store,
            result_store,
            shutdown_event,
            url_pairs,
            spill_store,
            delta_context,
            claim_token,
            DEFAULT_JOB_CLAIM_SECONDS,
            policy_file_sha256,
        )
        if crawled is None:
            return
        job, response_payload = crawled
        await publish_async_crawl_success(
            request_id,
            job_store=job_store,
            result_store=result_store,
            response_payload=response_payload,
            job=job,
            owner=job.owner,
            webhook_url=webhook_url,
            claim_token=claim_token,
            container=container,
            policy_file_sha256=policy_file_sha256,
        )
    except asyncio.CancelledError:
        await _record_shutdown_cancel(
            request_id, job_store, webhook_url, claim_token, container, policy_file_sha256
        )
        raise
    except Exception as exc:
        await _record_async_failure(
            exc, request_id, job_store, webhook_url, claim_token, container, policy_file_sha256
        )


async def _record_async_failure(
    exc: BaseException,
    request_id: str,
    job_store: JobStore,
    webhook_url: WebhookTarget | None,
    claim_token: str,
    container: EffectContainer,
    policy_file_sha256: str | None,
) -> None:
    """Record a failed async crawl and emit its failure webhook envelope."""
    await _record_failure(
        request_id,
        job_store,
        str(exc),
        webhook_url,
        claim_token,
        container,
        policy_file_sha256=policy_file_sha256,
    )


class _QueueWaitExceeded(Exception):
    """A queued crawl waited past its bound; the runner records FAILED with this text."""


@contextlib.asynccontextmanager
async def acquire_crawl_slot(
    payload: CrawlRequest, crawl_settings: CrawlerSettings | None = None
) -> AsyncGenerator[asyncio.Semaphore, None]:
    """Hold one runner slot for the ``async with`` body, releasing it on exit.

    The bound is what this crawl itself may spend, so a queue never owns more time
    than the work; the door owns the release, so no consumer can leak a slot.
    """
    slot = async_crawl_semaphore(crawl_settings)
    wait_bound = job_batch_timeout_seconds(payload)
    try:
        async with asyncio.timeout(wait_bound):
            await slot.acquire()
    except TimeoutError:
        raise _QueueWaitExceeded(f"crawl_queue_wait_exceeded after {wait_bound:.0f}s") from None
    try:
        yield slot
    finally:
        slot.release()


async def _crawl_under_semaphore(
    request_id: str,
    payload: CrawlRequest,
    crawl_settings: CrawlerSettings,
    job_store,
    result_store,
    shutdown_event: asyncio.Event,
    url_pairs: list[tuple[str, NormalizedUrl]] | None,
    spill_store: CrawlSpillStore | None,
    delta_context: DeltaContext | None,
    claim_token: str,
    claim_seconds: float,
    policy_file_sha256: str | None = None,
) -> tuple[CrawlJobState, dict[str, object]] | None:
    """Claim, then crawl under the bounded semaphore; return (job, payload) or None.
    A runner cancelled while queued must leave a RUNNING row, or the failure recorder
    has no row to fail and the webhook is lost."""
    job = await _claim_running(request_id, job_store, claim_token, claim_seconds)
    if job is None:
        return None
    abort = RunAbort()
    forward = asyncio.create_task(abort.bind_shutdown(shutdown_event))
    # One keeper renews for the whole life; a refused renewal aborts the crawl.
    keeper = LeaseKeeper(job_store, request_id, claim_token, claim_seconds=claim_seconds, abort=abort)
    try:
        try:
            async with acquire_crawl_slot(payload, crawl_settings):
                response_payload = await _crawl_and_build_response(
                    request_id,
                    payload,
                    crawl_settings,
                    abort,
                    url_pairs,
                    job,
                    job_store,
                    spill_store=spill_store,
                    delta_context=delta_context,
                    policy_file_sha256=policy_file_sha256,
                )
        except BaseException:
            if abort.lost:
                return None
            raise
    finally:
        forward.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await forward
        await keeper.aclose()
        if abort.lost:
            logger.warning(
                "async_crawl_lease_lost",
                extra={
                    "request_id": redact_urls_in_text(request_id),
                    "reason": abort.lost_reason,
                },
            )
    if response_payload is None:
        return None
    return job, response_payload


async def _claim_running(
    request_id: str, job_store, claim_token: str, claim_seconds: float
) -> CrawlJobState | None:
    """Load the job and claim RUNNING via CAS with a runner lease."""
    job = await job_store.aload(request_id)
    if job is None:
        logger.error("async_crawl_job_missing", extra={"request_id": request_id})
        return None
    claimed = await job_store.aset_status(
        request_id,
        JobStatus.RUNNING,
        expected=JobStatus.PENDING,
        claimed_by=claim_token,
        claim_now=time.time(),
        claim_seconds=claim_seconds,
    )
    if not claimed:
        logger.error("async_crawl_claim_lost", extra={"request_id": request_id})
        return None
    return await job_store.aload(request_id)


__all__ = ["acquire_crawl_slot", "async_crawl_semaphore", "run_async_crawl"]


async def _crawl_and_build_response(
    request_id: str,
    payload: CrawlRequest,
    crawl_settings: CrawlerSettings,
    abort: RunAbort,
    url_pairs: list[tuple[str, NormalizedUrl]] | None,
    job,
    job_store,
    *,
    spill_store: CrawlSpillStore | None = None,
    delta_context: DeltaContext | None = None,
    policy_file_sha256: str | None = None,
) -> dict[str, object] | None:
    """Execute the crawl, observe metrics, and build the unified response."""
    _crawl_started = time.monotonic()
    result = await execute_crawl(
        payload,
        settings=crawl_settings,
        shutdown_event=abort.event,
        url_pairs=url_pairs,
        spill_store=spill_store,
        policy_file_sha256=policy_file_sha256,
    )
    result["request_id"] = request_id
    await record_crawl_completion(
        result,
        _crawl_started,
        event="crawl_request_completed",
        logger=logger,
        caller_id=job.owner,
    )
    response_model = await abuild_unified_crawl_response(
        result.get("results", []),
        adapt=build_unified_result,
        options=EnvelopeOptions(
            request_id=request_id,
            submitted_count=result.get("submitted_count"),
            policy_schema_version=result.get("policy_schema_version", ""),
            policy_file_sha256=result.get("policy_file_sha256"),
            chunking=payload.policy.chunking,
            policy_manifest=result.get("policy_manifest"),
            delivery_failures=[item for item in result.get("delivery_failures", []) if isinstance(item, int)],
            receipt_signer=receipt_signer_for(crawl_settings),
        ),
        delta_context=delta_context,
    )
    _persist_unified_job_results(job, response_model)
    # Lost claim: do not persist stale results or publish as owner.
    if abort.lost:
        return response_model.model_dump()
    if not await job_store.asave(job):
        # The row moved under the crawl; the terminal CAS below is fenced the same
        # way, so the pinned CAS-loss trace reports it and nothing here is silent.
        logger.warning(
            "async_crawl_results_write_refused",
            extra={"request_id": redact_urls_in_text(request_id)},
        )
    return response_model.model_dump()


def _persist_unified_job_results(job, response_model: UnifiedCrawlResponse) -> None:
    """Write the unified results and the two single-shot stats back onto ``job``.

    Single-shot jobs have no frontier, so "discovered" is undefined and only
    what happened is reported; the whole-site runner owns discovery stats.
    """
    response_payload = response_model.model_dump()

    def _failed(item) -> bool:
        status = item.get("status") if isinstance(item, dict) else getattr(item, "status", None)
        return is_failure_status(status)

    unified_results = response_model.results
    failed = sum(1 for item in unified_results if _failed(item))
    job.results = [response_payload]
    job.policy_manifest = response_model.policy_manifest
    job.stats = {
        "total_crawled": len(unified_results),
        "total_failed": failed,
    }


def _failure_log_text(error: str) -> str:
    """The log form of one failure: a crawl target's path can be its credential.

    One door for every failure sink here, so no call site chooses the mask; the
    runner never needs the path, and the recorded terminal text is unchanged.
    """
    return redact_urls_in_text(error, mask_path=True)


async def _record_shutdown_cancel(
    request_id: str,
    job_store,
    webhook_url: WebhookTarget | None,
    claim_token: str,
    container: EffectContainer,
    policy_file_sha256: str | None = None,
) -> None:
    """Land the FAILED write through a second cancellation; a lost write is named."""
    logger.error("async_crawl_failed", extra={"request_id": request_id, "error": "cancelled_shutdown"})

    def _name_lost(completed: asyncio.Future) -> None:
        if completed.cancelled():
            return
        failure = completed.exception()
        if failure is not None:
            logger.warning(
                "async_crawl_terminal_write_lost",
                extra={"request_id": request_id, "error": _failure_log_text(str(failure))},
            )

    recorded = await shielded_with_naming(
        arecord_terminal_failure(job_store, request_id, "cancelled_shutdown", claimed_by=claim_token),
        _name_lost,
    )
    if recorded and webhook_url is not None:
        await deliver_failure_webhook(webhook_url, request_id, container, policy_file_sha256)


async def _record_failure(
    request_id: str,
    job_store,
    error: str,
    webhook_url: WebhookTarget | None,
    claim_token: str,
    container: EffectContainer,
    *,
    shielded: bool = False,
    policy_file_sha256: str | None = None,
) -> None:
    """Record the terminal FAILED write and POST the error webhook when it won.

    ``shielded`` keeps the write alive through a second cancellation (the
    shutdown path); the webhook is never shielded -- it is droppable.
    """
    logger.error(
        "async_crawl_failed",
        extra={"request_id": request_id, "error": _failure_log_text(error)},
    )
    if not shielded:
        recorded = await arecord_terminal_failure(job_store, request_id, error, claimed_by=claim_token)
    else:
        recorded = await asyncio.shield(
            arecord_terminal_failure(job_store, request_id, error, claimed_by=claim_token)
        )
    if recorded and webhook_url is not None:
        await deliver_failure_webhook(webhook_url, request_id, container, policy_file_sha256)
