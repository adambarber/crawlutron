"""Cancelling a job stops its runner and releases the lease (#1782).

The CAS owns the row; the task must be cancelled with it, and the claim must not
survive on a terminal row, or boot recovery skips a fresh claim nobody renews.
"""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_runner
from crawlutron.storage.job_store import JobStatus, JobStore
from tests._clocks import bounded_join
from tests._job_drivers import _seed_job
from tests._job_harnesses import ScriptedExecute, _wait_status

ROOT = "http://example.test/root"
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}


def _store(tmp_path) -> JobStore:
    from tests._job_harnesses import make_job_store

    return make_job_store(tmp_path)


def _start_hung(store: JobStore):
    job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    hang = asyncio.Event()
    job_runner.install_execute_crawl(ScriptedExecute(results=[], hang=hang))
    task = job_runner.start_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
    return job, hang, task


async def test_cancel_stops_the_runner_so_no_batch_runs_after_the_row_says_cancelled(tmp_path):
    """The delete door cancelled the task; cancel left it crawling a whole batch."""
    store = _store(tmp_path)
    job, hang, task = _start_hung(store)
    try:
        await _wait_status(store, job.job_id, {"running"})
        await job_runner.cancel_job(job.job_id, store)
        cancelled = await job_store_state(store, job.job_id)
        assert cancelled.status is JobStatus.CANCELLED
        assert cancelled.claimed_by is None, "a terminal row must not carry a live runner's claim"
        assert task.done(), "cancel must stop the tracked task"
        assert hang.is_set() is False, "the scripted crawl was never released, so it was cancelled"
    finally:
        hang.set()
        await bounded_join(hang, task)
        store.close()


async def job_store_state(store: JobStore, job_id: str):
    """The row as read back after the cancel."""
    state = await store.aload(job_id)
    assert state is not None
    return state
