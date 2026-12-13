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

from crawlutron.service.job_lifecycle import SHUTDOWN_GRACE_SECONDS
from crawlutron.storage.safe_db import StorageError
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, Handle, NamedRegistry, ScopeRefused, TaskScope
from safe_url.url_redaction import redact_urls_in_text

if TYPE_CHECKING:
    from crawlutron.storage.job_store import JobStore

logger = logging.getLogger(__name__)

#: One storage-retry backoff for every claim-lease renewal in the service.
_STORAGE_RETRY_BACKOFF_SECONDS: Final[float] = 0.01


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

    ``lost`` is a refused renewal only: a transient storage error is retried instead,
    because one failed heartbeat must never fail a crawl that is still succeeding.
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
        abort: asyncio.Event | None = None,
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
        self._closed = False
        self._handle: Handle | None = None
        self._scope = TaskScope.process(
            registry=NamedRegistry(
                name="lease-keeper",
                limit=Count(1),
                retry_after=Duration(_STORAGE_RETRY_BACKOFF_SECONDS),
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

    def aborted(self) -> bool:
        """Whether the keeper told its runner to stop the in-flight work."""
        return self._abort is not None and self._abort.is_set()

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
                owned = await self._renew_once()
                if owned is False:
                    self._mark_lost()
                    return
                if owned is None:
                    await self._note_unconfirmed()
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
            self._mark_lost()

    def _mark_lost(self) -> None:
        """Record the loss, and stop in-flight work whose results nobody may keep."""
        self._lost.set()
        if self._abort is not None:
            self._abort.set()

    async def _note_unconfirmed(self) -> None:
        """One unconfirmed tick: the claim stays ours until a whole bound passes unrenewed."""
        logger.warning("claim_renewal_unconfirmed", extra={"job_id": redact_urls_in_text(self._job_id)})
        if self._clock() - self._last_renewed_at >= self._claim_seconds:
            self._mark_lost()

    async def _renew_once(self) -> bool | None:
        """One tick: retry pressure inside the cadence; a refusal is the only verdict."""
        for _ in range(max(1, int(self._interval / _STORAGE_RETRY_BACKOFF_SECONDS / 2))):
            owned = await renew_claim(self._store, self._job_id, self._token, clock=self._clock)
            if owned is not None:
                return owned
            await asyncio.sleep(_STORAGE_RETRY_BACKOFF_SECONDS)
        return None


__all__ = ["LeaseKeeper", "keeper_interval_seconds"]
