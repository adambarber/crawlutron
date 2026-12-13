"""The runner's per-batch reload asks for a head window, not the whole queue.

A windowed store read is only half the fix: the loop must pass the limit, or the
reload falls back to reading (and persisting) every queued row on every tick.
"""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_runner
from crawlutron.service.job_frontier import BATCH_SIZE
from crawlutron.storage.job_store import CrawlJobState, JobStore
from tests._job_drivers import _seed_job
from tests._job_harnesses import ScriptedExecute, make_job_store
from tests._result_builders import engine_result

ROOT = "http://example.test/root"
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}
QUEUED = 20


def _recording_reloads(store: JobStore, monkeypatch) -> list[int | None]:
    """Every ``frontier_limit`` the runner's batch reload passes, in order."""
    recorded: list[int | None] = []
    real = store.areload_state

    async def recording(job_id: str, *, frontier_limit: int | None = None) -> CrawlJobState | None:
        recorded.append(frontier_limit)
        return await real(job_id, frontier_limit=frontier_limit)

    monkeypatch.setattr(store, "areload_state", recording)
    return recorded


async def test_the_runner_batch_reload_carries_the_window_limit(tmp_path, monkeypatch):
    """Every loop reload names BATCH_SIZE: the mutant is a reload without it.

    Dropping the limit in the runner reads 21 rows for an eight-row batch, which
    is the whole-table read this arc removes, and this row reds on it.
    """
    store = make_job_store(tmp_path)
    frontier = [ROOT] + [f"http://example.test/p{i}" for i in range(QUEUED)]
    job = _seed_job(store, ROOT, POLICY, frontier=frontier)
    recorded = _recording_reloads(store, monkeypatch)
    job_runner.install_execute_crawl(ScriptedExecute(scripts={ROOT: [engine_result(ROOT, "rendered")]}))
    try:
        await job_runner.run_job(
            job_id=job.job_id,
            job_store=store,
            settings=CrawlerSettings.from_mapping({}),
            shutdown_event=asyncio.Event(),
        )
    finally:
        job_runner.reset_execute_crawl()

    assert recorded, "the loop issued no batch reload at all"
    assert len(recorded) >= 3, f"the loop ran {len(recorded)} reloads; the row needs several batches"
    assert set(recorded) == {BATCH_SIZE}, f"a loop reload read without the window: {recorded}"
    drained = await store.aload(job.job_id)
    assert drained is not None and len(drained.visited) == len(frontier), "the loop did not drain the queue"
