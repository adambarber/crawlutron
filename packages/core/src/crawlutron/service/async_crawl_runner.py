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
from crawlutron.service.crawl_executor import execute_crawl
from crawlutron.service.effects import EffectBounds, EffectContainer
from crawlutron.service.job_frontier import job_batch_timeout_seconds
from crawlutron.service.job_lifecycle import shielded_with_naming
from crawlutron.service.job_runner import arecord_terminal_failure
from crawlutron.service.main_helpers import record_crawl_completion
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    abuild_unified_crawl_response,
)
from crawlutron.service.unified_shaping import build_unified_result
from crawlutron.service.webhooks import webhook_drain_deadline_seconds
from crawlutron.storage.job_store import (
    DEFAULT_JOB_CLAIM_SECONDS,
    CrawlJobState,
    JobStatus,
)
from crawlutron.storage.result_store import CrawlSpillStore
from crawlutron.transport.timeouts import Timeouts
from crawlutron.vocabulary.taxonomy import is_failure_status
from safe_url.normalized_url import NormalizedUrl
from safe_url.url_redaction import redact_urls_in_text

logger = logging.getLogger(__name__)


# Module-level holders, one per width: bounded so a flood of 202s cannot spawn unbounded
# concurrent crawls; loop-bound, rebuilt when the loop changes, width re-read from environ.
@dataclass(frozen=True)
class _SemaphoreHolder:
    """The webhook semaphore, the loop it was built for, and the width it bounds."""

    semaphore: asyncio.Semaphore
    loop: asyncio.AbstractEventLoop | None
    width: int


#: Two widths on one loop are supported, so the accessor keys holders by width: a
#: rebuild under a holder with slots taken strands its waiters on an abandoned semaphore.
_SEMAPHORE_HOLDERS: dict[int, _SemaphoreHolder] = {}


def _webhook_crawl_width(crawl_settings: CrawlerSettings | None = None) -> int:
    """Background crawl width: the knob, else the budget the held settings carry."""
    held = get_cached_settings() if crawl_settings is None else crawl_settings
    return webhook_crawl_width(held.global_concurrency)


def _build_async_crawl_semaphore(width: int) -> asyncio.Semaphore:
    """Construct the webhook-crawl semaphore at the width the caller already resolved.

    The width is resolved per call (not at import) so a reset re-reads
    ``CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY``; mirrors the pooled clients' late-bound ``build``.
    """
    return asyncio.Semaphore(width)


def async_crawl_semaphore(crawl_settings: CrawlerSettings | None = None) -> asyncio.Semaphore:
    """Return the webhook-crawl semaphore for the caller's width on the running loop.

    Lazily constructed (no event-loop dependency at import) and rebuilt whenever
    the loop changes; a width keeps its own holder so its waiters keep their slots.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    width = _webhook_crawl_width(crawl_settings)
    holder = _SEMAPHORE_HOLDERS.get(width)
    if holder is not None and holder.loop is loop:
        return holder.semaphore
    # Check-then-set is safe because asyncio is cooperative: one loop per thread
    # runs this to completion between awaits -- nothing can interleave.
    if any(other.loop is not loop for other in _SEMAPHORE_HOLDERS.values()):
        _SEMAPHORE_HOLDERS.clear()
    _SEMAPHORE_HOLDERS[width] = _SemaphoreHolder(_build_async_crawl_semaphore(width), loop, width)
    return _SEMAPHORE_HOLDERS[width].semaphore


def _reset() -> None:
    """Drop every width's webhook-crawl semaphore holder."""
    _SEMAPHORE_HOLDERS.clear()


def _has() -> bool:
    """Whether any width's webhook-crawl semaphore holder is cached right now."""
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
) -> None:
    """Run a single-shot crawl in the background, persisting results to job_store
    through PENDING -> RUNNING -> COMPLETED/FAILED and POSTing when ``webhook_url``
    is set. ``url_pairs`` carries the gate's admitted batch, never rebuilt."""
    claim_token = f"async:{request_id}:{time.monotonic_ns()}"
    claim_seconds = DEFAULT_JOB_CLAIM_SECONDS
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
            claim_seconds,
        )
        if crawled is None:
            return
        job, response_payload = crawled
        await _publish_success(
            request_id,
            job_store=job_store,
            result_store=result_store,
            response_payload=response_payload,
            owner=job.owner,
            webhook_url=webhook_url,
            claim_token=claim_token,
            container=container,
        )
    except asyncio.CancelledError:
        await _record_shutdown_cancel(request_id, job_store, webhook_url, claim_token, container)
        raise
    except Exception as exc:
        await _record_failure(request_id, job_store, str(exc), webhook_url, claim_token, container)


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
) -> tuple[CrawlJobState, dict[str, object]] | None:
    """Claim, then crawl under the bounded semaphore; return (job, payload) or None.

    The claim precedes the semaphore: a runner cancelled while queued must leave a
    RUNNING row, or the failure recorder has no row to fail and the webhook is lost.
    """
    job = await _claim_running(request_id, job_store, claim_token, claim_seconds)
    if job is None:
        return None
    stop = asyncio.Event()
    abort = asyncio.Event()
    forward = asyncio.create_task(_forward_shutdown(shutdown_event, abort))
    # The lease is renewed while queued too, so a long queue never looks abandoned.
    heartbeat = asyncio.create_task(
        _heartbeat_claim(request_id, job_store, claim_token, claim_seconds, stop, abort)
    )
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
            )
    finally:
        stop.set()
        forward.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await forward
        await heartbeat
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


async def _forward_shutdown(shutdown_event: asyncio.Event, abort: asyncio.Event) -> None:
    await shutdown_event.wait()
    abort.set()


async def _heartbeat_claim(
    request_id: str,
    job_store,
    claim_token: str,
    claim_seconds: float,
    stop: asyncio.Event,
    abort: asyncio.Event,
) -> None:
    interval = max(1.0, min(30.0, claim_seconds / 3))
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            return
        except TimeoutError:
            if not await job_store.arenew_job_claim(request_id, claim_token, now=time.time()):
                abort.set()
                return


__all__ = ["run_async_crawl", "async_crawl_semaphore", "acquire_crawl_slot"]


async def _crawl_and_build_response(
    request_id: str,
    payload: CrawlRequest,
    crawl_settings: CrawlerSettings,
    shutdown_event: asyncio.Event,
    url_pairs: list[tuple[str, NormalizedUrl]] | None,
    job,
    job_store,
    *,
    spill_store: CrawlSpillStore | None = None,
    delta_context: DeltaContext | None = None,
) -> dict[str, object]:
    """Execute the crawl, observe metrics, and build the unified response.

    Job results and stats are written here: the store is the single source of
    truth for async jobs; unified results are dict-tolerant (never crash stats).
    """
    _crawl_started = time.monotonic()
    result = await execute_crawl(
        payload,
        settings=crawl_settings,
        shutdown_event=shutdown_event,
        url_pairs=url_pairs,
        spill_store=spill_store,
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
        ),
        delta_context=delta_context,
    )
    _persist_unified_job_results(job, response_model)
    await job_store.asave(job)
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
    job.stats = {
        "total_crawled": len(unified_results),
        "total_failed": failed,
    }


async def _publish_success(
    request_id: str,
    *,
    job_store,
    result_store,
    response_payload: dict[str, object],
    owner,
    webhook_url: WebhookTarget | None,
    claim_token: str,
    container: EffectContainer,
) -> None:
    """CAS COMPLETED, store the payload, POST the webhook. Bounded by the container."""
    published = await job_store.aset_status(
        request_id,
        JobStatus.COMPLETED,
        expected=JobStatus.RUNNING,
        claimed_by=claim_token,
        require_owner=True,
        clear_claim=True,
    )
    if not published:
        return
    try:
        await result_store.aput(request_id, response_payload, owner=owner)
    except Exception as exc:
        logger.warning(
            "crawl_result_store_failed",
            extra={"request_id": request_id, "error_type": type(exc).__name__},
        )
    await _deliver_webhook(webhook_url, response_payload, container)


async def _deliver_webhook(
    webhook_url: WebhookTarget | None, payload: dict[str, object], container: EffectContainer
) -> None:
    """One bounded delivery of the admitted target; admission lived at the door."""
    if webhook_url is None:
        return
    from crawlutron.service.webhooks import post_webhook_guarded

    read_timeout = Timeouts.defaults().read

    async def _webhook_op() -> None:
        await post_webhook_guarded(webhook_url, payload)

    await container.webhook_post(
        target=webhook_url,
        payload=payload,
        op=_webhook_op,
        timeout_seconds=read_timeout,
        caller_timeout_seconds=read_timeout,
        bounds=EffectBounds(
            timeout_seconds=0.0,
            caller_timeout_seconds=read_timeout,
            floor_seconds=read_timeout,
            min_seconds=webhook_drain_deadline_seconds(),
        ),
    )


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
        await _deliver_failure_webhook(webhook_url, request_id, container)


async def _deliver_failure_webhook(
    webhook_url: WebhookTarget, request_id: str, container: EffectContainer
) -> None:
    """POST the failure envelope, never at the cost of the terminal write."""
    with contextlib.suppress(Exception):
        error_payload = (
            await abuild_unified_crawl_response(
                [],
                options=EnvelopeOptions(request_id=request_id, success=False),
                adapt=build_unified_result,
            )
        ).model_dump()
        await _deliver_webhook(webhook_url, error_payload, container)


async def _record_failure(
    request_id: str,
    job_store,
    error: str,
    webhook_url: WebhookTarget | None,
    claim_token: str,
    container: EffectContainer,
    *,
    shielded: bool = False,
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
        await _deliver_failure_webhook(webhook_url, request_id, container)
