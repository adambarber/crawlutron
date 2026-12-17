"""An admitted request is counted once: the async door's own row admits it.

Four concurrent anonymous async accepts must all answer 202 and one more must refuse;
the sync-slot door keeps that bound when both representations are in flight at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
from crawlutron.service.job_recovery import recover_and_start_pending_jobs
from crawlutron.storage.caller_key_store import CallerKeyStore
from crawlutron.storage.job_store import CrawlJobState, JobStore
from tests._admission_hooks import parked_insert
from tests._app_harnesses import mounted_app
from tests._async_harnesses import expect_quota_refused
from tests._clocks import await_signalled, await_until
from tests.factories.client import post_crawl, quota_client

if TYPE_CHECKING:
    from httpx import AsyncClient, Response

#: The anonymous capability default, read from the model: raising the product default
#: is not how these rows go green, and a moved bound must fail them by name.
BOUND = CallerIdentity().max_concurrency
ANONYMOUS = CallerIdentity().caller_id

assert BOUND == 4, f"the anonymous bound moved to {BOUND}: these rows are written against four"


class _ParkedEngine:
    """A crawl engine whose page work waits on a test-owned event, counting entries."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.admitted = 0

    async def __call__(
        self,
        payload: object,
        *,
        settings: object = None,
        shutdown_event: asyncio.Event | None = None,
        url_pairs: object = None,
        spill_store: object = None,
    ) -> dict[str, object]:
        self.admitted += 1
        await self.release.wait()
        return {"request_id": "sync", "results": [], "submitted_count": 0, "policy_schema_version": ""}


@pytest.fixture
def parked_runner(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Park the async runner at the door's module attribute: rows persist, no crawl runs."""
    from crawlutron_rest.api import crawl_endpoint

    started: list[str] = []

    def _parked(job_id: str, factory: object) -> None:
        started.append(job_id)

    monkeypatch.setattr(crawl_endpoint, "start_tracked_task", _parked)
    return started


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> _ParkedEngine:
    """Park sync crawls inside ``execute_crawl``: each one holds its slot until released."""
    from crawlutron_rest.api import crawl_endpoint

    parked = _ParkedEngine()
    monkeypatch.setattr(crawl_endpoint, "execute_crawl", parked)
    return parked


def _durable_slots(store: JobStore) -> int:
    """Slots reserved in the job store's own file, read past the tracker (main.py:215)."""
    with contextlib.closing(sqlite3.connect(store.db_path)) as conn:
        row = conn.execute("SELECT COUNT(*) FROM coordination_sync_slots").fetchone()
        return 0 if row is None else int(row[0])


@contextlib.asynccontextmanager
async def _quota_client(
    tmp_path: Path,
) -> AsyncGenerator[tuple[AsyncClient, JobStore, CallerConcurrencyTracker, CallerKeyStore]]:
    """A quota client whose tracker's slots live in the job store's own file (main.py:215)."""
    async with quota_client(tmp_path) as (client, store, results, keys):
        yield client, store, mounted_app(client).state.concurrency_tracker, keys


async def _sync_crawls(
    client: AsyncClient, engine: _ParkedEngine, total: int, *, parked: int
) -> list[asyncio.Task[Response]]:
    """Start ``total`` sync crawls and yield the loop until ``parked`` of them hold a slot."""
    body = {"url": "http://example.com/"}
    tasks = [asyncio.create_task(client.post("/v1/crawl", json=body)) for _ in range(total)]
    reached = f"{parked} of {total} sync crawls to reach the engine"
    await await_until(lambda: engine.admitted == parked, reached)
    return tasks


async def _released(engine: _ParkedEngine, tasks: list[asyncio.Task[Response]]) -> list[Response]:
    """Release every parked sync crawl and return the responses in submission order."""
    engine.release.set()
    return await asyncio.gather(*tasks)


async def _first_refusal(tasks: list[asyncio.Task[Response]]) -> Response:
    """Yield the loop until a task finishes, then return that response (an admission refusal)."""
    await await_until(lambda: any(task.done() for task in tasks), "a sync admission refusal")
    finished = next(task for task in tasks if task.done())
    if finished.exception() is not None:
        return pytest.fail(f"the first admission to settle raised {finished.exception()!r}")
    return finished.result()


async def _accept_parked(client: AsyncClient, parked: list[str], total: int) -> Response:
    """Start one async accept and wait until it is inside its admit window."""
    accepted = asyncio.create_task(post_crawl(client))
    try:
        await await_until(lambda: len(parked) == total, f"async accept {total} to reach its runner")
    except AssertionError:
        accepted.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await accepted
        raise
    return await accepted


async def test_four_concurrent_anonymous_async_accepts_all_answer_202(
    tmp_path: Path, parked_runner, monkeypatch: pytest.MonkeyPatch
):
    """Kills a slot reserved beside the accept's own row: the fourth counts four, not eight."""
    async with _quota_client(tmp_path) as (client, store, _tracker, _keys):
        committed: list[str] = []
        window_open = asyncio.Event()

        async def _hold(job: CrawlJobState) -> None:
            """Hold the completed insert, so every request stays inside its admit window."""
            await window_open.wait()

        monkeypatch.setattr(
            store,
            "acreate_single_shot",
            parked_insert(store, observe=lambda job: committed.append(job.job_id), after=_hold),
        )
        tasks = [asyncio.create_task(post_crawl(client)) for _ in range(BOUND)]
        await await_until(
            lambda: len(committed) == BOUND or any(task.done() for task in tasks),
            "every accept to commit its row or be refused",
        )
        window_open.set()
        responses = [await task for task in tasks]
        refused = [
            (response.status_code, response.json()) for response in responses if response.status_code != 202
        ]
        assert refused == [], (
            f"an admitted request was counted twice: statuses "
            f"{[response.status_code for response in responses]} for {BOUND} concurrent anonymous "
            f"accepts with windows open, refusals {refused}"
        )
        assert await store.aactive_count_for_caller(ANONYMOUS) == BOUND


async def test_the_bound_refuses_at_the_bound_and_admits_below_it(tmp_path: Path, parked_runner):
    """Kills ``>=`` flipped to ``>``: three live, the fourth admits, the fifth refuses."""
    async with _quota_client(tmp_path) as (client, store, _tracker, _keys):
        for index in range(1, BOUND):
            assert (await _accept_parked(client, parked_runner, index)).status_code == 202
        assert await store.aactive_count_for_caller(ANONYMOUS) == BOUND - 1

        at_the_bound = await post_crawl(client)
        assert at_the_bound.status_code == 202, (
            f"the accept that fills the bound was refused: {at_the_bound.status_code} {at_the_bound.text}"
        )
        assert await store.aactive_count_for_caller(ANONYMOUS) == BOUND

        over_the_bound = await post_crawl(client)
        expect_quota_refused(over_the_bound)
        assert over_the_bound.json()["details"] == {"limit": BOUND, "requested": BOUND}, over_the_bound.json()
        assert await store.aactive_count_for_caller(ANONYMOUS) == BOUND


async def test_the_sync_door_still_admits_four_with_slots_alone(tmp_path: Path, engine):
    """Kills making every door row-backed: five concurrent sync crawls keep four slots, one refusal."""
    async with _quota_client(tmp_path) as (client, store, tracker, _keys):
        tasks = await _sync_crawls(client, engine, BOUND + 1, parked=BOUND)
        expect_quota_refused(await _first_refusal(tasks))
        assert engine.admitted == BOUND, f"the sync door admitted {engine.admitted} crawls, expected {BOUND}"
        assert await tracker.sync_in_flight(ANONYMOUS) == BOUND
        assert await store.aactive_count_for_caller(ANONYMOUS) == 0, "a sync crawl wrote a job row"

        statuses = [response.status_code for response in await _released(engine, tasks)]
        assert statuses.count(200) == BOUND
        assert await tracker.sync_in_flight(ANONYMOUS) == 0


async def test_four_parked_sync_slots_refuse_the_next_async_accept(tmp_path: Path, engine, parked_runner):
    """Kills counting rows only in the insert: four slots fill the bound against an async accept."""
    async with _quota_client(tmp_path) as (client, _store, _tracker, _keys):
        tasks = await _sync_crawls(client, engine, BOUND, parked=BOUND)
        refused = await post_crawl(client)
        expect_quota_refused(refused)
        assert refused.json()["details"] == {"limit": BOUND, "requested": BOUND}, refused.json()
        assert len(parked_runner) == 0, "the refused accept still started its runner"
        statuses = [response.status_code for response in await _released(engine, tasks)]
        assert statuses.count(200) == BOUND


async def test_one_async_row_and_three_slots_fill_the_bound_for_the_sync_door(
    tmp_path: Path, engine, parked_runner
):
    """Kills a sync door that stops counting rows: an async row takes the fourth place."""
    async with _quota_client(tmp_path) as (client, store, _tracker, _keys):
        tasks = await _sync_crawls(client, engine, BOUND - 1, parked=BOUND - 1)
        accepted = await post_crawl(client)
        assert accepted.status_code == 202, accepted.text
        assert len(parked_runner) == 1

        expect_quota_refused(await client.post("/v1/crawl", json={"url": "http://example.com/"}))
        assert engine.admitted == BOUND - 1
        statuses = [response.status_code for response in await _released(engine, tasks)]
        assert statuses.count(200) == BOUND - 1
        assert await store.aactive_count_for_caller(ANONYMOUS) == 1


async def test_a_cancelled_async_accept_before_its_insert_reserves_nothing(
    tmp_path: Path, parked_runner, monkeypatch: pytest.MonkeyPatch
):
    """Kills reserving a slot beside the accept's own row: a spent slot leaks capacity."""
    async with _quota_client(tmp_path) as (client, store, tracker, _keys):
        entered = asyncio.Event()
        reserved: list[str] = []
        real_reserve = tracker.reserve

        async def _counted(caller_id: str, *, max_concurrency: int | None = None) -> None:
            """Record every slot the row-backed door takes, so a stray one is measurable."""
            reserved.append(caller_id)
            await real_reserve(caller_id, max_concurrency=max_concurrency)

        async def _hold() -> None:
            """Park the accept before its row lands, so cancelling it strands nothing."""
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(tracker, "reserve", _counted)
        monkeypatch.setattr(store, "acreate_single_shot", parked_insert(store, park=_hold))
        task = asyncio.create_task(post_crawl(client))
        await await_signalled(entered, "the accept to reach its insert")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert await store.aactive_count_for_caller(ANONYMOUS) == 0, "a cancelled accept left a job row"
        assert reserved == [], "the row-backed door took a slot beside its own row"
        assert len(parked_runner) == 0


async def test_the_sync_door_decides_the_async_row_inside_its_transaction(
    tmp_path: Path, engine, parked_runner, monkeypatch: pytest.MonkeyPatch
):
    """Kills a pre-read count: a sync admit on a stale row count over-admits past the bound."""
    from crawlutron.storage.coordination_sync_slots import CoordinationSyncSlotsStore

    async with _quota_client(tmp_path) as (client, store, _tracker, _keys):
        await _sync_crawls(client, engine, BOUND - 1, parked=BOUND - 1)
        at_the_write = asyncio.Event()
        gate = asyncio.Event()
        real_areserve = CoordinationSyncSlotsStore.areserve

        async def _parked_write(
            self: CoordinationSyncSlotsStore,
            caller_id: str,
            max_concurrency: int,
            slot_id: str | None = None,
            now: float | None = None,
        ) -> str:
            """Park before the durable decision, so the async row lands on a stale pre-read."""
            at_the_write.set()
            await gate.wait()
            return await real_areserve(self, caller_id, max_concurrency, slot_id, now)

        monkeypatch.setattr(CoordinationSyncSlotsStore, "areserve", _parked_write)
        sync_tasks = [asyncio.create_task(client.post("/v1/crawl", json={"url": "http://example.com/"}))]
        await await_signalled(at_the_write, "the sync door to reach its durable write")
        accepted = await post_crawl(client)
        assert accepted.status_code == 202, accepted.text
        assert await store.aactive_count_for_caller(ANONYMOUS) == 1
        gate.set()
        await await_until(
            lambda: engine.admitted == BOUND or any(task.done() for task in sync_tasks),
            "the parked sync admit to decide",
        )
        assert engine.admitted == BOUND - 1, f"the sync door over-admitted: {engine.admitted} crawls ran"
        expect_quota_refused(await _first_refusal(sync_tasks))


async def test_a_replayed_create_excludes_its_own_row_then_hits_the_generation_fence(
    tmp_path: Path, parked_runner
):
    """Kills counting the row the upsert owns: admission excludes its own row,
    then the generation fence refuses the replay.
    """
    from crawlutron.models.crawl_policy import CrawlPolicy
    from crawlutron.storage.job_store_admission import RowAdmission
    from crawlutron.storage.safe_db import RowWriteRefused

    async with _quota_client(tmp_path) as (client, store, _tracker, _keys):
        for index in range(1, BOUND + 1):
            accepted = await _accept_parked(client, parked_runner, index)
            assert accepted.status_code == 202, accepted.text
        assert await store.aactive_count_for_caller(ANONYMOUS) == BOUND
        replayed = parked_runner[-1]
        with pytest.raises(RowWriteRefused) as refused:
            await store.acreate(
                "http://example.com/",
                CrawlPolicy(),
                owner=ANONYMOUS,
                job_id=replayed,
                admission=RowAdmission(BOUND),
            )
        assert refused.value.tombstoned is False
        assert await store.aactive_count_for_caller(ANONYMOUS) == BOUND, "the replay added a row"


async def test_a_cancel_at_the_reserve_await_leaves_no_durable_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Kills appending the slot id after the durable write: a cancel strands the slot (#1964)."""
    from crawlutron.storage.coordination_sync_slots import CoordinationSyncSlotsStore

    async with _quota_client(tmp_path) as (client, store, tracker, _keys):
        wrote = asyncio.Event()
        gate = asyncio.Event()
        real_areserve = CoordinationSyncSlotsStore.areserve

        async def _park_after_write(
            self: CoordinationSyncSlotsStore,
            caller_id: str,
            max_concurrency: int,
            slot_id: str | None = None,
            now: float | None = None,
        ) -> str:
            written = await real_areserve(self, caller_id, max_concurrency, slot_id, now)
            wrote.set()
            await gate.wait()
            return written

        monkeypatch.setattr(CoordinationSyncSlotsStore, "areserve", _park_after_write)
        task = asyncio.create_task(client.post("/v1/crawl", json={"url": "http://example.com/"}))
        await await_signalled(wrote, "the sync door to write its durable slot")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await await_until(lambda: _durable_slots(store) == 0, "the discarded slot row to be deleted")
        assert await tracker.sync_in_flight(ANONYMOUS) == 0


async def test_a_cancel_whose_discard_fails_keeps_the_slot_for_a_later_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Kills holding the id only after the write: a failed discard must leave a retry handle."""
    from crawlutron.storage.coordination_sync_slots import CoordinationSyncSlotsStore

    async with _quota_client(tmp_path) as (client, store, tracker, _keys):
        wrote = asyncio.Event()
        gate = asyncio.Event()
        failed = asyncio.Event()
        deletes = 0
        real_areserve = CoordinationSyncSlotsStore.areserve
        real_arelease = CoordinationSyncSlotsStore.arelease

        async def _park_after_write(
            self: CoordinationSyncSlotsStore,
            caller_id: str,
            max_concurrency: int,
            slot_id: str | None = None,
            now: float | None = None,
        ) -> str:
            written = await real_areserve(self, caller_id, max_concurrency, slot_id, now)
            wrote.set()
            await gate.wait()
            return written

        async def _fails_once(self: CoordinationSyncSlotsStore, caller_id: str, slot_id: str) -> None:
            nonlocal deletes
            deletes += 1
            if deletes == 1:
                failed.set()
                raise RuntimeError("the discard write failed")
            await real_arelease(self, caller_id, slot_id)

        monkeypatch.setattr(CoordinationSyncSlotsStore, "areserve", _park_after_write)
        monkeypatch.setattr(CoordinationSyncSlotsStore, "arelease", _fails_once)
        task = asyncio.create_task(client.post("/v1/crawl", json={"url": "http://example.com/"}))
        await await_signalled(wrote, "the sync door to write its durable slot")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await await_signalled(failed, "the discard task to fail its delete")
        assert _durable_slots(store) == 1, "a failed discard left no durable row to retry"
        await tracker.release(ANONYMOUS)
        assert _durable_slots(store) == 0, "the held id did not delete the slot the discard left"


async def test_a_cancel_after_the_insert_leaves_one_pending_row(
    tmp_path: Path, parked_runner, monkeypatch: pytest.MonkeyPatch
):
    """Pins the reaper: a cancel after the insert leaves a PENDING row, owned by boot recovery."""
    async with _quota_client(tmp_path) as (client, store, tracker, _keys):
        entered = asyncio.Event()

        async def _hold(job: CrawlJobState) -> None:
            """Park the accept after its row lands, so the cancellation hits a live job."""
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(store, "acreate_single_shot", parked_insert(store, after=_hold))
        task = asyncio.create_task(post_crawl(client))
        await await_signalled(entered, "the accept to hold its committed row")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await await_until(lambda: len(parked_runner) == 0, "no runner to start")
        assert await store.aactive_count_for_caller(ANONYMOUS) == 1, "the committed row is the request"
        assert _durable_slots(store) == 0, "a row-backed accept reserved a slot"
        assert await tracker.sync_in_flight(ANONYMOUS) == 0
        # The reaper is boot recovery: it starts this PENDING row or retires it FAILED (#1673).
        started: list[str] = []

        def _start(job_id: str, *_: object) -> asyncio.Task[None]:
            started.append(job_id)
            return asyncio.create_task(asyncio.sleep(0))

        recovered = await recover_and_start_pending_jobs(
            store, CrawlerSettings.from_mapping({}), asyncio.Event(), _start
        )
        assert await store.aactive_count_for_caller(ANONYMOUS) == 0, (
            "recovery left the cancelled request's row live: it started or retired it"
        )
        assert recovered == len(started), "recovery reported a start count it did not make"


async def test_four_concurrent_jobs_posts_all_answer_200(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Kills the same double count on /v1/jobs: four concurrent posts persist, the fifth refuses."""
    from crawlutron.service import job_runner
    from crawlutron_rest.api.jobs_router import router as jobs_router
    from tests._admission_hooks import parked_create
    from tests._quota_harness import service_client

    def _parked_start(job_id: str, *args: object) -> None:
        return None

    monkeypatch.setattr(job_runner, "start_job", _parked_start)
    async with service_client(tmp_path, routers={"jobs": jobs_router}) as (client, store, _keys):
        committed: list[str] = []
        window_open = asyncio.Event()

        async def _hold(job: CrawlJobState) -> None:
            """Hold every completed insert, so all four posts sit inside their admit window."""
            await window_open.wait()

        monkeypatch.setattr(
            store,
            "acreate",
            parked_create(store, observe=lambda job: committed.append(job.job_id), after=_hold),
        )
        body = {"root_url": "http://example.com/"}
        tasks = [asyncio.create_task(client.post("/v1/jobs", json=body)) for _ in range(BOUND)]
        await await_until(lambda: len(committed) == BOUND, "four whole-site rows to commit")
        assert await store.aactive_count_for_caller(ANONYMOUS) == BOUND
        window_open.set()
        responses = await asyncio.gather(*tasks)
        assert [response.status_code for response in responses] == [200] * BOUND, [
            response.text for response in responses if response.status_code != 200
        ]

        expect_quota_refused(await client.post("/v1/jobs", json=body))
        assert await store.aactive_count_for_caller(ANONYMOUS) == BOUND
