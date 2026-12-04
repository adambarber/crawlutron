"""A wedged RUNNING row is rewound by the runtime sweep, not only at boot.

#1642: ``recover_orphaned_running_jobs`` had no production call site, so a runner
that died without a terminal write left its row RUNNING until the next restart.
"""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service import retention_sweep
from crawlutron.service.job_lifecycle import start_tracked_task
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import allow_on_loop
from tests._clocks import arrange_clock
from tests._retention_sweep_support import NOW, stores

#: The claim the dead runner never renewed: stale long before the sweep's clock.
_DEAD_CLAIM_SECONDS = 60.0


def _wedged_row(job_store):
    """A RUNNING row claimed by a runner that stopped renewing its lease."""
    with allow_on_loop():
        job = job_store.create("http://example.com/", {"strategies": ["HTTP_DECLARED_CRAWLER"]})
        claimed = job_store.set_status(
            job.job_id,
            JobStatus.RUNNING,
            expected=JobStatus.PENDING,
            claimed_by="runner-that-died",
            claim_now=NOW,
            claim_seconds=_DEAD_CLAIM_SECONDS,
        )
    assert claimed, "the wedged row must be claimed for the test to mean anything"
    return job


def _one_tick_then_stop(loop: asyncio.AbstractEventLoop, stop: asyncio.Event, passes: list[float]):
    """A retention pass that records its clock and then ends the sweep loop."""

    def one_pass(
        job_store, result_store, *, grace_seconds: float, terminal_retention_seconds: float, now: float
    ) -> int:
        passes.append(now)
        loop.call_soon_threadsafe(stop.set)
        return 0

    return one_pass


def _never_claims(job_id, job_store, settings, shutdown_event):
    """A runner seam that registers without claiming: this file tests the rewind."""
    return start_tracked_task(job_id, lambda: asyncio.sleep(0))


async def test_a_dead_runners_row_is_rewound_by_the_runtime_sweep(tmp_path, monkeypatch):
    """One sweep tick retires the stale claim through the recovery door."""
    job_store, result_store = stores(tmp_path)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    passes: list[float] = []
    sweep_state, sweep_clock = arrange_clock(NOW + 3600.0)
    monkeypatch.setattr(
        retention_sweep, "retention_maintenance_once", _one_tick_then_stop(loop, stop, passes)
    )
    try:
        job = _wedged_row(job_store)
        await asyncio.wait_for(
            retention_sweep.sweep_retention_forever(
                job_store,
                result_store,
                stop,
                settings=CrawlerSettings.from_mapping({}),
                start_runner=_never_claims,
                interval_seconds=0.0,
                clock=sweep_clock,
            ),
            timeout=30,
        )
        assert passes == [sweep_state["now"]], "the sweep pass must read the loop's own clock"
        row = await job_store.aload(job.job_id)
        assert row is not None and row.status is JobStatus.PENDING and row.claimed_by is None, (
            "a RUNNING row whose runner died must be rewound by the runtime sweep, "
            f"not left wedged as {row.status if row else None} under {row.claimed_by if row else None}"
        )
    finally:
        job_store.close()
        result_store.close()
