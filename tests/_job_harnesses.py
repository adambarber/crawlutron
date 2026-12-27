"""Job-runner test harness: stores, fake engine seams, and the job-state waits.

The waits are LEVEL-triggered on a store-write generation, not a poll racing a
deadline: a write that landed before the waiter armed is observed, never lost."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from typing import TYPE_CHECKING

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from crawlutron.admission.policy import PolicyLike
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.json_value import JsonValue
from crawlutron.models.taxonomy import Classification
from crawlutron.storage.job_store import TERMINAL_STATUSES, JobStatus, JobStore
from tests._app_harnesses import harness_app
from tests._clocks import await_until
from tests._dependency_overrides import bind_base_overrides

if TYPE_CHECKING:
    from crawlutron.models.result_record import ProducerEnvelope
    from safe_url.normalized_url import NormalizedUrl

from tests._job_drivers import (
    _create_api_job,
    _seed_job,
    assert_settled,
    drive_job,
    job_limits,
    post_api_job,
    post_render_with_pool,
    raw_job_row,
    recording_execute,
    run_api_job,
    run_scripted_api_job,
    run_seeded_job,
    run_seeded_scripted_job,
    run_to_terminal,
    submit_blocked_job,
    write_row_policy,
)
from tests._job_store_doubles import (
    _StoreListener,
    frontier,
    loaded_job,
    make_crawled_job_store,
    make_job_store,
    seed_frontier,
    single_shot_job,
    single_shot_orphan,
)
from tests._policy_factories import canonical
from tests._result_builders import engine_result

#: Hang guard for the store waits. Deliberately NOT ``HANG_GUARD_SECONDS``: that one guards waits for a task
#: the SAME loop has already scheduled, and such a task either runs on the next turn or never.
STORE_HANG_GUARD_SECONDS = 30.0

#: The service suites' common crawl root and declared policy.
SERVICE_ROOT_URL = "http://example.test/root"
SERVICE_POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}


#: The statuses a job settles in, as the store spells them.
_SETTLED_STATUSES = frozenset(status.value for status in TERMINAL_STATUSES)


_JOINABLE_STATUSES = _SETTLED_STATUSES - {JobStatus.CANCELLED.value}


async def run_job_with_engine(engine, job_id: str, store: JobStore, **run_kwargs) -> None:
    """Install an engine seam for one run and always reset it afterwards."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.service import job_runner

    job_runner.install_execute_crawl(engine)
    try:
        await job_runner.run_job(
            job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event(), **run_kwargs
        )
    finally:
        job_runner.reset_execute_crawl()


async def run_job_control_test(
    app: FastAPI,
    job_store: JobStore,
    job_id: str,
    action: str,
    expected_status: int = 422,
) -> None:

    async with ASGITransport(app=app) as transport:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(f"/v1/jobs/{job_id}/control", json={"action": action})
            assert resp.status_code == expected_status


async def _execution_urls(payload, hang: asyncio.Event | None):
    if hang is not None and not hang.is_set():
        await hang.wait()
    if hasattr(payload, "urls") and hasattr(payload, "url"):
        urls = payload.urls if payload.urls is not None else ([payload.url] if payload.url else [])
    else:
        urls = payload.get("urls") or [payload.get("url")]
    return [canonical(url) for url in urls]


def _execution_payload(
    results: list[EngineCrawlResult], submitted_count: int, *, request_id: str | None = None
) -> ProducerEnvelope:
    from crawlutron.storage.ids import new_request_id

    return {
        "request_id": request_id or new_request_id(),
        "results": results,
        "submitted_count": submitted_count,
        "policy_schema_version": "test",
    }


def scripted_engine(monkeypatch, target, scripted: ScriptedExecute) -> None:
    """Swap ``target``'s execute_crawl for a scripted stand-in: the shared
    engine seam both delta door tests patch (HTTP door and MCP tool)."""

    async def _execute(
        payload_dict, *, settings, shutdown_event, url_pairs=None, spill_store=None, policy_file_sha256=None
    ):
        del url_pairs, spill_store, policy_file_sha256
        return await scripted(payload_dict, settings=settings, shutdown_event=shutdown_event)

    monkeypatch.setattr(target, "execute_crawl", _execute)


class _RealStoreProxy:
    """A real store proxy delegating close and unknown attributes to its store."""

    _real: JobStore

    def close(self) -> None:
        """Own nothing: the real store's life belongs to the test that built it."""
        self._real.close()

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


class ScriptedExecute:
    """The engine seam, faked, owning the per-URL attempt count.

    The count belongs to the fetcher, not the caller (four wrappers collapsed
    into one). ``scripts``: per-URL sequences; unscripted URLs succeed."""

    def __init__(
        self,
        scripts: dict[str, list[EngineCrawlResult]] | None = None,
        *,
        results: list[EngineCrawlResult] | None = None,
        hang: asyncio.Event | None = None,
        request_id: str | None = None,
    ):
        self._request_id = request_id
        if (scripts is None) == (results is None):
            raise AssertionError("ScriptedExecute takes exactly one of scripts= or results=")
        # Keys are URL identities: caller-spelled text is admitted here (so a key like "http://example.test"
        if scripts is not None:
            self._scripts = {canonical(url).raw: list(seq) for url, seq in scripts.items()}
        else:
            self._scripts = {r.original_url: [r] for r in results or []}
        self._default: Classification = (
            Classification.rendered if scripts is not None else Classification.site_error
        )
        self._hang = hang
        self.attempts: dict[str, int] = {}
        self.started = asyncio.Event()
        self.cancelled_batches = 0
        self.finished_batches = 0

    def _entry(self, url: NormalizedUrl) -> EngineCrawlResult:
        sequence = self._scripts.get(url.raw)
        if sequence is None:
            return engine_result(url, self._default)
        return sequence.pop(0) if len(sequence) > 1 else sequence[0]

    async def __call__(self, payload_dict, *, settings, shutdown_event):
        self.started.set()
        try:
            urls = await _execution_urls(payload_dict, self._hang)
        except asyncio.CancelledError:
            self.cancelled_batches += 1
            raise
        self.finished_batches += 1
        for url in urls:
            self.attempts[url.raw] = self.attempts.get(url.raw, 0) + 1
        return _execution_payload([self._entry(url) for url in urls], len(urls), request_id=self._request_id)


def _make_app(job_store):
    from crawlutron_rest.api.jobs_router import router as jobs_router

    app = harness_app(jobs_router)
    shutdown = asyncio.Event()
    bind_base_overrides(app, job_store=job_store, shutdown_event=shutdown)
    return app


def keyed_jobs_client(store):
    """An AsyncClient over the jobs app as an authenticated keyed caller."""
    from httpx import ASGITransport, AsyncClient

    from crawlutron.models.caller_identity import CallerIdentity
    from crawlutron_rest.api.caller_auth import get_caller_identity

    app = _make_app(store)
    app.dependency_overrides[get_caller_identity] = lambda: CallerIdentity(
        caller_id="key_a", authenticated=True
    )
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _join_runner_task(job_id: str) -> bool:
    """Await the runner task for ``job_id`` if one is registered and live: its own event, bounded by the hang
    guard so a stalled runner fails by name instead of hanging the store edge it never reaches."""
    from crawlutron.service import job_lifecycle

    task = job_lifecycle.tracked_task(job_id)
    if task is None or task.done():
        return False
    await await_until(task.done, f"the runner for job {job_id} to stop")
    return True


async def _next_store_edge(store: JobStore, job_id: str, listener: _StoreListener) -> None:
    """Block until the next write to ``job_id``, or fail naming what never came.

    Level-triggered on the generation: a write that landed before the waiter
    armed is observed instead of being lost to a stale ``clear()``.
    """
    deadline = listener.loop.time() + STORE_HANG_GUARD_SECONDS
    while True:
        # A write that already landed advanced the generation past what we
        # observed: observe it instead of clearing the edge and sleeping.
        if listener.generation != listener._observed:
            listener._observed = listener.generation
            return
        listener.event.clear()
        if listener.generation != listener._observed:
            listener._observed = listener.generation
            return  # a publish raced the clear
        remaining = deadline - listener.loop.time()
        if remaining <= 0:
            break
        try:
            await asyncio.wait_for(listener.event.wait(), remaining)
        except TimeoutError:
            break
    last_state = await store.aload(job_id)
    raise AssertionError(
        f"no write reached job {job_id} for {STORE_HANG_GUARD_SECONDS}s. No store-write "
        "generation advanced in that time: the store was not written to at all, "
        f"which is a wedge rather than slow progress. Last state: {last_state}"
    )


async def _wait_for(job_store, job_id: str, satisfied, *, join_task: bool):
    """Block until ``satisfied(job)`` holds; return that job.

    Subscribe, then read, then wait -- the state can already be what the caller
    asked for; clearing after the read keeps the wait lossless."""
    bus = getattr(job_store, "status_bus", None)
    if bus is None:
        raise AssertionError(
            "this job store has no status bus: build it with make_job_store() so "
            "job-state waits are edge-triggered instead of polling a deadline"
        )
    listener = bus.subscribe(job_id)
    try:
        while True:
            job = await job_store.aload(job_id)
            if job is not None and satisfied(job):
                return job
            if join_task and await _join_runner_task(job_id):
                continue  # the row may have moved; re-read before waiting again
            await _next_store_edge(job_store, job_id, listener)
    finally:
        listener.close()


async def _wait_status(job_store, job_id: str, statuses: Collection[str]) -> str:
    """Block until ``job_id`` holds one of ``statuses``; return the status name.

    A terminal wait joins the live runner task (no deadline at all); an
    intermediate-state predicate falls back to the hang guard alone."""
    job = await _wait_for(
        job_store,
        job_id,
        lambda row: row.status.value in statuses,
        join_task=bool(statuses) and frozenset(statuses) <= _JOINABLE_STATUSES,
    )
    return job.status.value


async def _wait_until(job_store, job_id: str, predicate):
    """Block until ``predicate(job)`` holds; return that job.

    The predicate ranges over the whole row (frontier length, stat counters), so
    ``save`` is the edge source rather than the status CAS alone.
    """
    return await _wait_for(job_store, job_id, predicate, join_task=False)


def _execution_policy(policy: PolicyLike | None) -> PolicyLike:
    effective = dict(policy or {})
    limits_raw = effective.get("limits")
    limits: dict[str, JsonValue] = limits_raw if isinstance(limits_raw, dict) else {}
    limits.setdefault("max_depth", 1)
    limits.setdefault("max_pages", 0)
    limits.setdefault("respect_robots", False)
    effective["limits"] = limits
    discovery_raw = effective.get("discovery")
    discovery: dict[str, JsonValue] = discovery_raw if isinstance(discovery_raw, dict) else {}
    discovery.setdefault("sitemaps", False)
    effective["discovery"] = discovery
    return effective


def arm_claim_then_shutdown(monkeypatch, store, shutdown) -> None:
    """Wrap the store's status write so a successful claim immediately sets shutdown."""
    real_status = store.aset_status

    async def claim_then_shutdown(*args, **kwargs):
        claimed = await real_status(*args, **kwargs)
        shutdown.set()
        return claimed

    monkeypatch.setattr(store, "aset_status", claim_then_shutdown)


def arm_first_claim_then_shutdown(monkeypatch, store, shutdown, *, on_later=None) -> None:
    """Wrap status writes: the first claim sets shutdown; later writes route through on_later."""
    real_status = store.aset_status
    calls = 0

    async def _status(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            claimed = await real_status(*args, **kwargs)
            shutdown.set()
            return claimed
        if on_later is not None:
            return await on_later(real_status, *args, **kwargs)
        return await real_status(*args, **kwargs)

    monkeypatch.setattr(store, "aset_status", _status)


__all__ = [
    "SERVICE_POLICY",
    "SERVICE_ROOT_URL",
    "ScriptedExecute",
    "_create_api_job",
    "_execution_payload",
    "_execution_policy",
    "_execution_urls",
    "_make_app",
    "_seed_job",
    "_wait_status",
    "_wait_until",
    "arm_claim_then_shutdown",
    "arm_first_claim_then_shutdown",
    "assert_settled",
    "drive_job",
    "frontier",
    "job_limits",
    "loaded_job",
    "make_crawled_job_store",
    "make_job_store",
    "post_api_job",
    "post_render_with_pool",
    "raw_job_row",
    "recording_execute",
    "run_api_job",
    "run_job_control_test",
    "run_job_with_engine",
    "run_scripted_api_job",
    "run_seeded_job",
    "run_seeded_scripted_job",
    "run_to_terminal",
    "scripted_engine",
    "seed_frontier",
    "single_shot_job",
    "single_shot_orphan",
    "submit_blocked_job",
    "write_row_policy",
]


def pause_claimed(job_store, job):
    """Move a PENDING job through RUNNING to PAUSED, asserting both transitions."""
    assert job_store.set_status(job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)
    assert job_store.set_status(job.job_id, JobStatus.PAUSED, expected=JobStatus.RUNNING)
    return job


def install_hung_scripted(root: str | None = None) -> asyncio.Event:
    """Install a scripted engine that hangs on an event; return that hang event."""
    from crawlutron.service import job_runner
    from tests._result_builders import GRAPH_ROOT

    hang = asyncio.Event()
    job_runner.install_execute_crawl(
        ScriptedExecute(results=[engine_result(root or GRAPH_ROOT, "rendered")], hang=hang)
    )
    return hang
