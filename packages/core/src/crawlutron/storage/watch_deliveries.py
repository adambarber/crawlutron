"""Durable watch webhook delivery outbox drain.

Claims due rows with CAS, POSTs the admitted target, deletes on delivery or
permanent failure, backs off on retryable. At-least-once by stable delivery id.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum
from typing import TYPE_CHECKING

from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service.webhooks import (
    DeliveryFailed,
    _serialize_webhook_payload,
    _should_retry,
    deliver_pinned_webhook,
    max_webhook_size,
)
from crawlutron.storage.ids import new_handle_hex
from crawlutron.storage.watch_store import WatchDeliveryRow, WatchStore
from crawlutron.vocabulary.limits import WEBHOOK_BACKOFF_BASE_MS, WEBHOOK_MAX_ATTEMPTS
from crawlutron_admit import Count, Duration, Grace, NamedRegistry, ScopeRefused, TaskScope
from safe_url.normalized_url import refusal_literals
from safe_url.url_redaction import redact_urls_in_text

if TYPE_CHECKING:
    from safe_url.host_policy import HostPolicy

_logger = logging.getLogger(__name__)


class WatchDeliveryKind(StrEnum):
    success = "success"
    failure = "failure"


class WatchDeliveryState(StrEnum):
    awaiting_terminal = "awaiting_terminal"
    ready = "ready"
    delivered = "delivered"
    failed = "failed"


__all__ = ["WatchDeliveryKind", "WatchDeliveryState", "drain_watch_deliveries"]

# One drain at a time per process; a hanging receiver must not stall the sweep
# tick that kicks it, and a second drainer's CAS loses and skips.
_DRAIN_SCOPE = TaskScope.process(
    registry=NamedRegistry("watch:delivery", Count(8), Duration(0.25)),
    grace=Grace(1.0),
)

# How long a drainer's claim on a due delivery stays fresh.
_DELIVERY_CLAIM_SECONDS = 300.0


def _announcement_payload(
    watch_id: str, url: str, interval_seconds: int, outcome: str, checked_at: float
) -> dict[str, object]:
    """One watch notification, shaped like the sweep's announcement."""
    return {
        "watch_id": watch_id,
        "url": url,
        "interval_seconds": interval_seconds,
        "outcome": outcome,
        "checked_at": checked_at,
    }


def _backoff_seconds(attempt: int) -> float:
    """Exponential backoff: base * 2**attempt seconds, never more than one minute."""
    return min(WEBHOOK_BACKOFF_BASE_MS / 1000.0 * (2**attempt), 60.0)


def _refusal_reason(error: ValueError) -> str:
    """The class a re-admission refusal renders: the URL boundary's own literal, or
    the credential class when the message is the secret law's prose (which names the
    offending parameter, so that text must never reach a sink).
    """
    text = str(error)
    return text if text in refusal_literals() else "credential_shaped_param"


async def _drop_delivery(store: WatchStore, row: WatchDeliveryRow, token: str, outcome: str) -> str:
    await store.adelete_delivery(row.delivery_id, token)
    return outcome


async def _post_delivery(
    store: WatchStore,
    row: WatchDeliveryRow,
    token: str,
    clock: Callable[[], float],
    target: WebhookTarget,
    payload_bytes: bytes,
) -> str:
    try:
        await deliver_pinned_webhook(
            target.delivery_url(),
            payload_bytes,
            host_policy=target.target.policy,
            delivery_id=row.delivery_id,
        )
        return await _drop_delivery(store, row, token, "delivered")
    except Exception as exc:
        if _should_retry(exc, row.attempts, WEBHOOK_MAX_ATTEMPTS):
            backoff = _backoff_seconds(row.attempts)
            await store.aupdate_delivery_backoff(
                row.delivery_id,
                token,
                attempts=row.attempts + 1,
                backoff=backoff,
                next_attempt=clock() + backoff,
                last_error=str(exc),
            )
            return "backed_off"
        return await _drop_delivery(store, row, token, "deleted_failed")


async def _deliver_one(
    store: WatchStore,
    host_policy: HostPolicy,
    row: WatchDeliveryRow,
    token: str,
    clock: Callable[[], float],
) -> str:
    """Claim-check one due delivery: resolve its target, POST once, then delete
    or back off. Returns the outcome word the drain logs."""
    if row.watch_id is None:
        return await _drop_delivery(store, row, token, "dropped")
    watch = await store.aget(row.watch_id)
    if watch is None or watch.webhook_url is None:
        return await _drop_delivery(store, row, token, "dropped")
    try:
        target = WebhookTarget.admit(watch.webhook_url, host_policy=host_policy)
    except ValueError as error:
        await store.arecord_webhook_refusal(watch.watch_id)
        _logger.warning(
            "watch_webhook_admission_failed",
            extra={
                "watch_id": watch.watch_id,
                "url": redact_urls_in_text(watch.webhook_url),
                "reason": redact_urls_in_text(_refusal_reason(error)),
            },
        )
        return await _drop_delivery(store, row, token, "deleted_permanent")
    payload = _announcement_payload(
        watch.watch_id, watch.url, watch.interval_seconds, row.outcome, row.checked_at
    )
    payload_bytes = _serialize_webhook_payload(payload, max_webhook_size())
    if payload_bytes is None:
        return await _drop_delivery(store, row, token, "deleted_permanent")
    return await _post_delivery(store, row, token, clock, target, payload_bytes)


async def drain_watch_deliveries(
    store: WatchStore,
    host_policy: HostPolicy,
    clock: Callable[[], float],
) -> int:
    """Claim due ready deliveries with CAS and POST each exactly once this pass.

    Returns how many rows were resolved (delivered, deleted, or backed off). A
    hung receiver is bounded by the per-POST timeout, never by the drain.
    """
    token = _drain_token()
    rows = await store.aclaim_due_deliveries(clock(), token, claim_seconds=_DELIVERY_CLAIM_SECONDS)
    resolved = 0
    for row in rows:
        await _deliver_one(store, host_policy, row, token, clock)
        resolved += 1
    return resolved


def _drain_token() -> str:
    """One drain's claim token: stable for the pass, so its claim/fence is CAS-safe."""
    return new_handle_hex()


def kick_watch_delivery_drain(
    store: WatchStore,
    host_policy: HostPolicy,
    clock: Callable[[], float],
) -> object | None:
    """Spawn one bounded, non-blocking drain of the delivery outbox.

    The sweep tick never awaits it; at the in-flight cap the drain is refused.
    """
    try:
        handle = _DRAIN_SCOPE.spawn_now(lambda: drain_watch_deliveries(store, host_policy, clock))
    except ScopeRefused:
        return None
    return handle.task
