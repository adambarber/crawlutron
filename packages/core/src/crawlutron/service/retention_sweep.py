"""The retention sweep reclaims garbage rows: tombstones past grace, terminal
jobs past retention, orphaned accumulators, expired results -- then truncates
the WAL.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.job_recovery import recover_and_start_pending_jobs
from crawlutron.service.staged_recovery import recover_staged_results
from crawlutron.service.sweep_loop import sweep_forever
from crawlutron.storage.coordination_store import store_executor
from crawlutron.storage.job_store import JobStore
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron.transport.freshness import default_clock
from crawlutron.vocabulary.limits import DEFAULT_RETENTION_SECONDS

#: One pass every five minutes, same cadence as the cache and spill sweeps.
RETENTION_SWEEP_INTERVAL_SECONDS = 300.0

#: Stated retention promise: garbage rows are held for one 24h window.
#: Production overrides each knob through CrawlerSettings.
DEFAULT_TOMBSTONE_GRACE_SECONDS = float(DEFAULT_RETENTION_SECONDS)

__all__ = [
    "DEFAULT_TOMBSTONE_GRACE_SECONDS",
    "RETENTION_SWEEP_INTERVAL_SECONDS",
    "retention_maintenance_once",
    "sweep_retention_forever",
]


def retention_maintenance_once(
    job_store: JobStore,
    result_store: CrawlResultStore,
    *,
    grace_seconds: float = DEFAULT_TOMBSTONE_GRACE_SECONDS,
    terminal_retention_seconds: float = float(DEFAULT_RETENTION_SECONDS),
    now: float | None = None,
) -> int:
    """Reap every garbage row class in one pass; return rows reclaimed.

    Garbage: tombstones past grace, terminal rows past retention, orphaned
    accumulators, expired results. Both windows come from settings in production.
    """
    now = default_clock() if now is None else float(now)
    reclaimed = job_store.reap_tombstones(grace_seconds=grace_seconds, now=now)
    reclaimed += job_store.reap_terminal_jobs(retention_seconds=terminal_retention_seconds, now=now)
    reclaimed += job_store.reap_orphan_accumulators()
    reclaimed += recover_staged_results(job_store, result_store)
    reclaimed += result_store.prune_expired(now=now)
    job_store.checkpoint()
    return reclaimed


async def sweep_retention_forever(
    job_store: JobStore,
    result_store: CrawlResultStore,
    shutdown_event: asyncio.Event,
    *,
    settings: CrawlerSettings,
    start_runner: Callable[..., asyncio.Task],
    interval_seconds: float = RETENTION_SWEEP_INTERVAL_SECONDS,
    grace_seconds: float = DEFAULT_TOMBSTONE_GRACE_SECONDS,
    terminal_retention_seconds: float = float(DEFAULT_RETENTION_SECONDS),
    clock: Callable[[], float] = default_clock,
) -> None:
    """Run one maintenance pass on a bounded cadence until shutdown.

    A failing pass is logged and the loop continues; the orphan rewind and the start
    of what it rewound both ride the same tick, so the tick owns PENDING (#1673).
    """

    async def tick() -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            store_executor(),
            functools.partial(
                retention_maintenance_once,
                job_store,
                result_store,
                grace_seconds=grace_seconds,
                terminal_retention_seconds=terminal_retention_seconds,
                now=clock(),
            ),
        )
        # One door for the rewind and the claim, so a rewound PENDING row is
        # handed to a runner before the tick returns instead of waiting for boot.
        await recover_and_start_pending_jobs(
            job_store,
            settings,
            shutdown_event,
            start_runner,
            now=clock(),
            retire_unresumable_pending=False,
        )

    await sweep_forever(
        tick,
        shutdown_event,
        interval_seconds=interval_seconds,
        log_key="retention_maintenance_pass_failed",
    )
