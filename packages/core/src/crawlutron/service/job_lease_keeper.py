"""One lease keeper renews a job's claim for its whole life (#2218).

The claim bound bounds a dead runner's row, never live work: a batch may outlive it
twentyfold, so renewal belongs to the job and storage pressure is retried, not lost.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Final

from crawlutron.models.lost_reason import LostReason
from crawlutron.service.job_lifecycle import SHUTDOWN_GRACE_SECONDS
from crawlutron.service.lease_signal import RunAbort
from crawlutron.storage.safe_db import StorageError
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, Handle, NamedRegistry, ScopeRefused, TaskScope
from safe_url.url_redaction import redact_urls_in_text

if TYPE_CHECKING:
    from crawlutron.storage.job_store import JobStore

logger = logging.getLogger(__name__)

#: The hint a refused keeper-scope spawn reports; a tick never retries inside itself.
_SPAWN_RETRY_HINT_SECONDS: Final[float] = 0.01


def keeper_interval_seconds(claim_seconds: float) -> float:
    """Renew at a third of the lease: two missed ticks still leave the claim live."""
    return claim_seconds / 3


async def renew_claim(
    job_store: JobStore,
    job_id: str,
    token: str,
    *,
    clock: Callable[[], float] = time.time,
) -> bool | None:
    """Renew once: True owned, False refused, None unconfirmed (pressure is not a verdict)."""
    try:
        return await job_store.arenew_job_claim(job_id, token, now=clock())
    except StorageError as unconfirmed:
        logger.warning(
            "claim_renewal_unconfirmed",
            extra={
                "job_id": redact_urls_in_text(job_id),
                "reason": type(unconfirmed).__name__,
            },
        )
        return None


class LeaseKeeper:
    """Renew one job's claim on a bounded cadence until closed or lost.

    ``lost`` is a refused renewal only: a transient storage error is retried by the
    next tick, because one failed heartbeat must never fail a crawl still succeeding.
    """

    __slots__ = (
        "_abort",
        "_closed",
        "_claim_seconds",
        "_clock",
        "_handle",
        "_interval",
        "_job_id",
        "_last_renewed_at",
        "_lost",
        "_lost_reason",
        "_scope",
        "_store",
        "_token",
    )

    def __init__(
        self,
        job_store: JobStore,
        job_id: str,
        token: str,
        *,
        claim_seconds: float,
        abort: RunAbort | asyncio.Event | None = None,
        clock: Callable[[], float] = time.time,
        interval_seconds: float | None = None,
    ) -> None:
        """Bind a keeper to one claim and start renewing it under the lifecycle door."""
        if claim_seconds <= 0:
            raise ValueError("a claim bound must be a positive duration")
        self._store = job_store
        self._job_id = job_id
        self._token = token
        self._claim_seconds = claim_seconds
        self._interval = (
            keeper_interval_seconds(claim_seconds) if interval_seconds is None else interval_seconds
        )
        self._clock = clock
        self._abort = abort
        self._last_renewed_at = clock()
        self._lost = asyncio.Event()
        self._lost_reason: LostReason | None = None
        self._closed = False
        self._handle: Handle | None = None
        self._scope = TaskScope.process(
            registry=NamedRegistry(
                name="lease-keeper",
                limit=Count(1),
                retry_after=Duration(_SPAWN_RETRY_HINT_SECONDS),
            ),
            grace=Grace(SHUTDOWN_GRACE_SECONDS),
        )
        self._handle = self._scope.spawn_now(self._renew_until_lost)

    @property
    def interval_seconds(self) -> float:
        """The cadence this keeper renews on."""
        return self._interval

    @property
    def lost(self) -> bool:
        """Whether a renewal was refused: a closed keeper is never lost."""
        return self._lost.is_set()

    @property
    def lost_reason(self) -> LostReason | None:
        """The typed cause of the lost claim, or None while the claim is ours."""
        return self._lost_reason

    def aborted(self) -> bool:
        """Whether the keeper told its runner to stop the in-flight work."""
        abort = self._abort
        if abort is None:
            return False
        return abort.lost if isinstance(abort, RunAbort) else abort.is_set()

    async def aclose(self) -> None:
        """Stop renewing through the lifecycle door; a repeated close is a no-op."""
        if self._closed:
            return
        self._closed = True
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            await self._scope.stop(handle, Grace(SHUTDOWN_GRACE_SECONDS))
        except ScopeRefused as refused:
            logger.warning(
                "lease_keeper_stop_refused",
                extra={"job_id": redact_urls_in_text(self._job_id), "reason": refused.reason.value},
            )

    async def _renew_until_lost(self) -> None:
        """Renew on the cadence; a refusal or a whole bound of silence is lost, a crash fails closed."""
        try:
            while True:
                # One attempt per tick: the cadence IS the retry, so a held lock costs one attempt.
                owned = await renew_claim(self._store, self._job_id, self._token, clock=self._clock)
                if owned is False:
                    self._mark_lost(LostReason.RENEWAL_REFUSED)
                    return
                if owned is None:
                    self._note_unconfirmed()
                    if self.lost:
                        return
                else:
                    self._last_renewed_at = self._clock()
                await asyncio.sleep(self._interval)
        except Exception as crashed:
            # Report here, not via the scope: a keeper that cannot renew must stop the work
            # now, and a self-finished task's observer would only run at the job's close.
            logger.error(
                "lease_keeper_crashed",
                extra={"job_id": redact_urls_in_text(self._job_id), "reason": type(crashed).__name__},
            )
            self._mark_lost(LostReason.KEEPER_CRASHED)

    def _mark_lost(self, reason: LostReason) -> None:
        """Record the typed loss, and stop in-flight work whose results nobody may keep."""
        if self._lost_reason is None:
            self._lost_reason = reason
        self._lost.set()
        abort = self._abort
        if isinstance(abort, RunAbort):
            abort.mark_lost(reason)
        elif abort is not None:
            abort.set()

    def _note_unconfirmed(self) -> None:
        """One unconfirmed tick: renew_claim logged it; a whole silent bound is lost."""
        if self._clock() - self._last_renewed_at >= self._claim_seconds:
            self._mark_lost(LostReason.UNCONFIRMED_EXPIRED)


__all__ = ["LeaseKeeper", "keeper_interval_seconds", "renew_claim"]
