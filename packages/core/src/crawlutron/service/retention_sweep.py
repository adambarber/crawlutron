"""The retention sweep reclaims garbage rows: tombstones past grace, orphaned
accumulators, expired results -- then truncates the WAL.

Grace default is 86400s (24h); the operative value comes from CrawlerSettings.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from crawlutron.service.job_recovery import recover_orphaned_running_jobs
from crawlutron.service.sweep_loop import sweep_forever
from crawlutron.storage.job_store import JobStore
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron.storage.safe_db import wal_checkpoint
from crawlutron.transport.freshness import default_clock

#: One pass every five minutes, same cadence as the cache and spill sweeps.
RETENTION_SWEEP_INTERVAL_SECONDS = 300.0

#: Stated retention promise: tombstones are reclaimed 24 hours after deletion.
#: Production overrides this via CrawlerSettings.retention_sweep_grace_seconds.
DEFAULT_TOMBSTONE_GRACE_SECONDS = 86400.0

__all__ = [
    "RETENTION_SWEEP_INTERVAL_SECONDS",
    "DEFAULT_TOMBSTONE_GRACE_SECONDS",
    "retention_maintenance_once",
    "sweep_retention_forever",
]


def retention_maintenance_once(
    job_store: JobStore,
    result_store: CrawlResultStore,
    *,
    grace_seconds: float = DEFAULT_TOMBSTONE_GRACE_SECONDS,
    now: float | None = None,
) -> int:
    """Reap every garbage row class in one pass; return rows reclaimed.

    Garbage: tombstones past grace (the operative value comes from settings,
    not this default), orphaned accumulators, expired results.
    """
    now = default_clock() if now is None else float(now)
    reclaimed = job_store.reap_tombstones(grace_seconds=grace_seconds, now=now)
    reclaimed += job_store.reap_orphan_accumulators()
    reclaimed += result_store.prune_expired(now=now)
    with job_store._lock:
        wal_checkpoint(job_store._conn)
    return reclaimed


async def sweep_retention_forever(
    job_store: JobStore,
    result_store: CrawlResultStore,
    shutdown_event: asyncio.Event,
    *,
    interval_seconds: float = RETENTION_SWEEP_INTERVAL_SECONDS,
    grace_seconds: float = DEFAULT_TOMBSTONE_GRACE_SECONDS,
    clock: Callable[[], float] = default_clock,
) -> None:
    """Run one maintenance pass on a bounded cadence until shutdown.

    A failing pass is logged and the loop continues; store work runs off the loop.
    The runtime orphan rewind rides the same tick, so a wedged RUNNING row is rewound.
    """

    async def tick() -> None:
        await asyncio.to_thread(
            retention_maintenance_once,
            job_store,
            result_store,
            grace_seconds=grace_seconds,
            now=clock(),
        )
        await recover_orphaned_running_jobs(job_store, now=clock())

    await sweep_forever(
        tick,
        shutdown_event,
        interval_seconds=interval_seconds,
        log_key="retention_maintenance_pass_failed",
    )
