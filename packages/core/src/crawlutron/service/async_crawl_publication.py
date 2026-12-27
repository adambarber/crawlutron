"""Terminal publication for async single-shot crawls: fence, recover, store, notify."""

from __future__ import annotations

import contextlib
import logging
import time
from dataclasses import dataclass
from typing import cast

from crawlutron.models.json_value import JsonValue
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service.effects import EffectBounds, EffectContainer, raise_for_effect_failure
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
    policy_file_sha256: str | None = None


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


def _supports_staging(store: object) -> bool:
    """Whether a result store exposes the claim-fenced staging protocol."""
    return all(
        callable(getattr(store, name, None)) for name in ("aput_staged", "apromote_staged", "adiscard_staged")
    )


async def _store_payload(pub: _Publication, claim_token: str) -> bool:
    """Stage the publication payload before the terminal CAS; False on refusal."""
    request_id = pub.request_id
    try:
        payload = cast("JsonValue", pub.response_payload)
        if _supports_staging(pub.result_store):
            await pub.result_store.aput_staged(request_id, payload, owner=pub.owner, claim_token=claim_token)
        else:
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
        return False
    return True


async def _discard_staged(pub: _Publication, claim_token: str) -> None:
    """Drop a staged payload after a lost CAS; final result rows are untouched."""
    if _supports_staging(pub.result_store):
        await pub.result_store.adiscard_staged(pub.request_id, claim_token=claim_token)


async def _lose_cas(pub: _Publication, claim_token: str, reason: str) -> None:
    """Discard the stage and log one named terminal-CAS loss."""
    await _discard_staged(pub, claim_token)
    logger.warning(
        "crawl_completion_cas_lost",
        extra={"request_id": redact_urls_in_text(pub.request_id), "reason": redact_urls_in_text(reason)},
    )


async def _promote_staged(pub: _Publication, claim_token: str) -> bool:
    """Promote the staged payload once the terminal CAS won."""
    if not _supports_staging(pub.result_store):
        return True
    try:
        promoted = await pub.result_store.apromote_staged(
            pub.request_id, owner=pub.owner, claim_token=claim_token
        )
    except Exception as exc:
        logger.warning(
            "crawl_result_promote_failed",
            extra={
                "request_id": redact_urls_in_text(pub.request_id),
                "error_type": redact_urls_in_text(type(exc).__name__),
            },
        )
        return False
    if not promoted:
        logger.warning(
            "crawl_result_promote_failed",
            extra={"request_id": redact_urls_in_text(pub.request_id)},
        )
    return bool(promoted)


def _log_failure_lost(pub: _Publication) -> None:
    """Log a refused failure CAS so the lost terminal trace is never silent."""
    logger.warning(
        "crawl_completion_failure_lost",
        extra={"request_id": redact_urls_in_text(pub.request_id)},
    )


async def _fail_promoted_row(pub: _Publication, claim_token: str) -> None:
    """A COMPLETED row whose staged payload never promoted fails closed with a webhook."""
    with contextlib.suppress(Exception):
        await _discard_staged(pub, claim_token)
    failed = await pub.job_store.aset_status(
        pub.request_id,
        JobStatus.FAILED,
        expected=JobStatus.COMPLETED,
        error="result_store_refused",
        clear_claim=True,
    )
    if not failed:
        _log_failure_lost(pub)
    if pub.webhook_url is not None:
        await deliver_failure_webhook(pub.webhook_url, pub.request_id, pub.container, pub.policy_file_sha256)


async def _save_retired(pub: _Publication, fresh: CrawlJobState, reason: str) -> bool:
    """Save a retired recovery row; a refused save logs the named CAS loss."""
    if await pub.job_store.asave(fresh):
        return True
    logger.warning(
        "crawl_completion_cas_lost",
        extra={"request_id": redact_urls_in_text(pub.request_id), "reason": redact_urls_in_text(reason)},
    )
    return False


async def _publish_retired_row(pub: _Publication, fresh: CrawlJobState, job: CrawlJobState) -> None:
    """Recover a finished crawl whose recovery-retired row lost its unclaimed work."""
    request_id = pub.request_id
    fresh.results = list(job.results)
    fresh.stats = dict(job.stats)
    if not await _save_retired(pub, fresh, "retired_row_moved"):
        return
    claim_token = f"retired:{request_id}:{time.monotonic_ns()}"
    if not await _store_payload(pub, claim_token):
        fresh.error = "result_store_refused"
        await _save_retired(pub, fresh, "retired_refusal_save_failed")
        if pub.webhook_url is not None:
            await deliver_failure_webhook(
                pub.webhook_url, pub.request_id, pub.container, pub.policy_file_sha256
            )
        return
    published = await pub.job_store.aset_status(
        request_id,
        JobStatus.COMPLETED,
        expected=JobStatus.FAILED,
        clear_claim=True,
    )
    if not published:
        await _lose_cas(pub, claim_token, "retired_cas_refused")
        return
    if not await _promote_staged(pub, claim_token):
        await _fail_promoted_row(pub, claim_token)
        return
    logger.warning(
        "crawl_completion_recovered_retired_row",
        extra={"request_id": redact_urls_in_text(request_id)},
    )
    await deliver_webhook(pub.webhook_url, pub.response_payload, pub.container)


async def _fail_owned_row(pub: _Publication, claim_token: str) -> None:
    """A RUNNING row whose payload store refused becomes FAILED, never COMPLETED."""
    failed = await pub.job_store.aset_status(
        pub.request_id,
        JobStatus.FAILED,
        expected=JobStatus.RUNNING,
        claimed_by=claim_token,
        require_owner=True,
        error="result_store_refused",
        clear_claim=True,
    )
    if not failed:
        _log_failure_lost(pub)
        return
    if pub.webhook_url is not None:
        await deliver_failure_webhook(pub.webhook_url, pub.request_id, pub.container, pub.policy_file_sha256)


async def _publish_owned_row(pub: _Publication, claim_token: str) -> None:
    """Stage the payload, CAS the still-owned RUNNING row to COMPLETED, then promote."""
    if not await _store_payload(pub, claim_token):
        await _fail_owned_row(pub, claim_token)
        return
    published = await pub.job_store.aset_status(
        pub.request_id,
        JobStatus.COMPLETED,
        expected=JobStatus.RUNNING,
        claimed_by=claim_token,
        require_owner=True,
        clear_claim=True,
    )
    if not published:
        await _lose_cas(pub, claim_token, "cas_refused")
        return
    if not await _promote_staged(pub, claim_token):
        await _fail_promoted_row(pub, claim_token)
        return
    await deliver_webhook(pub.webhook_url, pub.response_payload, pub.container)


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
    policy_file_sha256: str | None = None,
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
        policy_file_sha256=policy_file_sha256,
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
    """One bounded delivery of the admitted target; admission lived at the door.

    A FAILURE refusal or CRASHED guard error propagates; SUCCESS/TIMED_OUT are best-effort.
    """
    if webhook_url is None:
        return
    from crawlutron.service.webhooks import post_webhook_guarded

    read_timeout = Timeouts.defaults().read

    async def _webhook_op() -> None:
        await post_webhook_guarded(webhook_url, payload)

    result = await container.webhook_post(
        target=webhook_url,
        payload=payload,
        op=_webhook_op,
        timeout_seconds=read_timeout,
        caller_timeout_seconds=read_timeout,
        bounds=EffectBounds(
            floor_seconds=read_timeout,
            min_seconds=webhook_drain_deadline_seconds(),
        ),
    )
    raise_for_effect_failure(result)


async def deliver_failure_webhook(
    webhook_url: WebhookTarget,
    request_id: str,
    container: EffectContainer,
    policy_file_sha256: str | None = None,
) -> None:
    """POST the failure envelope, never at the cost of the terminal write."""
    with contextlib.suppress(Exception):
        error_payload = (
            await abuild_unified_crawl_response(
                [],
                options=EnvelopeOptions(
                    request_id=request_id, success=False, policy_file_sha256=policy_file_sha256
                ),
                adapt=build_unified_result,
            )
        ).model_dump()
        await deliver_webhook(webhook_url, error_payload, container)
