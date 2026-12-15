"""Terminal publication for async single-shot crawls: fence, recover, store, notify."""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from typing import cast

from crawlutron.models.json_value import JsonValue
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service.effects import EffectBounds, EffectContainer
from crawlutron.service.response_shaping import EnvelopeOptions, abuild_unified_crawl_response
from crawlutron.service.unified_shaping import build_unified_result
from crawlutron.service.webhooks import webhook_drain_deadline_seconds
from crawlutron.storage.job_store import CrawlJobState, JobKind, JobStatus, JobStore
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron.transport.timeouts import Timeouts
from safe_url.url_redaction import redact_urls_in_text

logger = logging.getLogger("crawlutron.service.async_crawl_runner")


@dataclass(frozen=True, slots=True)
class _Publication:
    """One terminal publication's inputs after the terminal CAS."""

    request_id: str
    job_store: JobStore
    result_store: CrawlResultStore
    response_payload: dict[str, object]
    owner: str
    webhook_url: WebhookTarget | None
    container: EffectContainer


def _is_retired_single_shot_row(row: CrawlJobState | None) -> bool:
    """Whether recovery retired this single-shot row without recording an error."""
    return (
        row is not None
        and row.kind is JobKind.SINGLE_SHOT
        and row.status is JobStatus.FAILED
        and row.claimed_by is None
        and row.error is None
    )


def _cas_lost_reason(row: CrawlJobState | None, claim_token: str) -> str:
    """Name why the fresh row no longer belongs to this runner's terminal CAS."""
    if row is None:
        return "row_missing"
    if row.status is not JobStatus.RUNNING:
        return f"row_status_{row.status.value}"
    if row.claimed_by != claim_token:
        return "claim_moved"
    return "cas_refused"


async def _store_and_notify(pub: _Publication) -> None:
    """Store the payload, failing the job on refusal, else deliver the webhook."""
    request_id = pub.request_id
    try:
        payload = cast("JsonValue", pub.response_payload)
        await pub.result_store.aput(request_id, payload, owner=pub.owner)
    except Exception as exc:
        logger.warning(
            "crawl_result_store_failed",
            extra={
                "request_id": redact_urls_in_text(request_id),
                "error_type": redact_urls_in_text(type(exc).__name__),
            },
        )
        logger.warning(
            "async_crawl_results_write_refused",
            extra={
                "request_id": redact_urls_in_text(request_id),
                "reason": "result_store_failed",
                "error_type": redact_urls_in_text(type(exc).__name__),
            },
        )
        await _demote_completed_row(pub)
        return
    await deliver_webhook(pub.webhook_url, pub.response_payload, pub.container)


async def _publish_retired_row(pub: _Publication, fresh: CrawlJobState, job: CrawlJobState) -> None:
    """Recover a finished crawl whose recovery-retired row lost its unclaimed work."""
    request_id = pub.request_id
    fresh.results = list(job.results)
    fresh.stats = dict(job.stats)
    if not await pub.job_store.asave(fresh):
        logger.warning(
            "crawl_completion_cas_lost",
            extra={"request_id": redact_urls_in_text(request_id), "reason": "retired_row_moved"},
        )
        return
    published = await pub.job_store.aset_status(
        request_id,
        JobStatus.COMPLETED,
        expected=JobStatus.FAILED,
        clear_claim=True,
    )
    if not published:
        logger.warning(
            "crawl_completion_cas_lost",
            extra={"request_id": redact_urls_in_text(request_id), "reason": "retired_cas_refused"},
        )
        return
    logger.warning(
        "crawl_completion_recovered_retired_row",
        extra={"request_id": redact_urls_in_text(request_id)},
    )
    await _store_and_notify(pub)


async def _demote_completed_row(pub: _Publication) -> None:
    """A COMPLETED row whose payload store refused is a FAILED job, never success."""
    demoted = await pub.job_store.aset_status(
        pub.request_id,
        JobStatus.FAILED,
        expected=JobStatus.COMPLETED,
        error="result_store_refused",
        clear_claim=True,
    )
    if not demoted:
        logger.warning(
            "crawl_completion_demote_lost",
            extra={"request_id": redact_urls_in_text(pub.request_id)},
        )
        return
    if pub.webhook_url is not None:
        await deliver_failure_webhook(pub.webhook_url, pub.request_id, pub.container)


async def _publish_owned_row(pub: _Publication, claim_token: str) -> None:
    """CAS the still-owned RUNNING row to COMPLETED, then store and notify."""
    published = await pub.job_store.aset_status(
        pub.request_id,
        JobStatus.COMPLETED,
        expected=JobStatus.RUNNING,
        claimed_by=claim_token,
        require_owner=True,
        clear_claim=True,
    )
    if not published:
        logger.warning(
            "crawl_completion_cas_lost",
            extra={"request_id": redact_urls_in_text(pub.request_id), "reason": "cas_refused"},
        )
        return
    await _store_and_notify(pub)


async def publish_async_crawl_success(
    request_id: str,
    *,
    job_store,
    result_store,
    response_payload: dict[str, object],
    job: CrawlJobState,
    owner,
    webhook_url: WebhookTarget | None,
    claim_token: str,
    container: EffectContainer,
) -> None:
    """Fence the terminal CAS on a fresh read, then store and notify."""
    pub = _Publication(
        request_id=request_id,
        job_store=job_store,
        result_store=result_store,
        response_payload=response_payload,
        owner=owner,
        webhook_url=webhook_url,
        container=container,
    )
    fresh = await job_store.aload(request_id)
    if fresh is not None and _is_retired_single_shot_row(fresh):
        await _publish_retired_row(pub, fresh, job)
        return
    if fresh is None or fresh.status is not JobStatus.RUNNING or fresh.claimed_by != claim_token:
        # A completed crawl that lost its terminal CAS must leave a trace: the row and
        # the webhook are the only remaining evidence, and silence loses both.
        logger.warning(
            "crawl_completion_cas_lost",
            extra={
                "request_id": redact_urls_in_text(request_id),
                "reason": _cas_lost_reason(fresh, claim_token),
            },
        )
        return
    await _publish_owned_row(pub, claim_token)


async def deliver_webhook(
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


async def deliver_failure_webhook(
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
        await deliver_webhook(webhook_url, error_payload, container)
