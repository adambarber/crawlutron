"""Frontier focus priority persists: queue round trip, the digest bite, refusals.

The persisted item is shared by the frontier table and the ``in_flight`` JSON
column; a zero priority is omitted so no-focus jobs keep their historical bytes.
"""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from crawlutron.admission.admission import JobAdmissionContext, requeue_admitted_pages
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.service.job_batch import absorb_batch
from crawlutron.service.job_frontier import pop_frontier
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry
from crawlutron.storage.job_store_collections import normalize_frontier
from crawlutron.storage.safe_db import allow_on_loop
from tests._job_drivers import raw_job_row
from tests._job_harnesses import keyed_jobs_client, loaded_job, seed_frontier
from tests._job_store_doubles import stored_frontier
from tests._policy_factories import (
    UNRESTRICTED_HOST_POLICY,
    admit,
    canonical,
    deployment_tier,
)
from tests._policy_factories import job_store as store_on

_ROOT = "https://example.test/root"
_GOOD = "https://example.test/good"
_BAD = "https://example.test/bad"
_MALFORMED_PRIORITIES = [
    pytest.param("high", id="text"),
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="-inf"),
    pytest.param(b"high", id="blob"),
    pytest.param(str(10**400), id="huge"),
]


@pytest.fixture
def store(tmp_path):
    """One real JobStore on its own database, closed on exit."""
    live = store_on(tmp_path / "jobs.db")
    yield live
    live.close()


def _entry(url: str, *, depth: int = 1, priority: float = 0.0) -> FrontierEntry:
    return FrontierEntry(url=canonical(url), depth=depth, priority=priority)


def _job_with_queue(store, urls: list[str], priorities: list[float]):
    job = store.create(_ROOT, CrawlPolicy())
    seed_frontier(
        job,
        [FrontierEntry(canonical(url), 1, priority) for url, priority in zip(urls, priorities, strict=True)],
    )
    store.save(job)
    return job


def test_a_shallower_duplicate_keeps_the_replacing_priority():
    """The record that wins the slot supplies its own priority; a deeper repeat drops."""
    url = "https://example.test/page"
    entries, dropped = normalize_frontier(
        [
            {"url": url, "depth": 3, "priority": 0.2},
            {"url": url, "depth": 1, "priority": 0.9},
            {"url": url, "depth": 4, "priority": 0.5},
        ],
        root_url=None,
        policy=CrawlPolicy(),
        host_policy=UNRESTRICTED_HOST_POLICY,
    )

    assert [(entry.depth, entry.priority) for entry in entries] == [(1, 0.9)]
    assert dropped == [url]


def test_a_mid_queue_priority_change_survives_the_reload(store):
    """The changed entry is not the last one: a suffix digest cannot see it."""
    first, second = "https://example.test/first", "https://example.test/second"
    job = _job_with_queue(store, [first, second], [0.0, 0.0])

    reloaded = loaded_job(store, job.job_id)
    reloaded.frontier[0] = _entry(first, priority=0.9)
    store.save(reloaded)

    assert [entry.priority for entry in loaded_job(store, job.job_id).frontier] == [0.9, 0.0]


def test_a_mid_queue_priority_change_survives_a_growing_queue(store):
    """A changed prefix entry plus an appended tail: the tail delta must not hide it."""
    first, second = "https://example.test/first", "https://example.test/second"
    job = _job_with_queue(store, [first, second], [0.0, 0.0])

    reloaded = loaded_job(store, job.job_id)
    reloaded.frontier[0] = _entry(first, priority=0.9)
    reloaded.frontier.append(_entry("https://example.test/third"))
    store.save(reloaded)

    assert [entry.priority for entry in loaded_job(store, job.job_id).frontier] == [0.9, 0.0, 0.0]


def test_a_frontier_rebind_is_a_mutation(store):
    """A wholesale rebind of the queue cannot look unchanged from a suffix."""
    first, second = "https://example.test/first", "https://example.test/second"
    job = _job_with_queue(store, [first, second], [0.0, 0.0])

    reloaded = loaded_job(store, job.job_id)
    reloaded.frontier = [_entry(first, priority=0.9), _entry(second)]
    store.save(reloaded)

    assert [entry.priority for entry in loaded_job(store, job.job_id).frontier] == [0.9, 0.0]


def test_an_untracked_frontier_list_never_skips_its_save(store):
    """object.__setattr__ bypasses the queue door; the persist must not trust it."""
    first, second = "https://example.test/first", "https://example.test/second"
    job = _job_with_queue(store, [first, second], [0.0, 0.0])

    reloaded = loaded_job(store, job.job_id)
    object.__setattr__(reloaded, "frontier", [_entry(first, priority=0.9), _entry(second)])
    store.save(reloaded)

    assert [entry.priority for entry in loaded_job(store, job.job_id).frontier] == [0.9, 0.0]


def test_a_changed_priority_survives_the_reload(store):
    """The digest bite: the queue item's identity includes its priority.

    A same-length in-place priority change used to hit the full-digest no-op
    branch, so the table kept 0.0 and the reload returned it.
    """
    job = _job_with_queue(store, ["https://example.test/child"], [0.0])

    reloaded = loaded_job(store, job.job_id)
    reloaded.frontier[0] = _entry("https://example.test/child", priority=0.9)
    store.save(reloaded)

    assert [entry.priority for entry in loaded_job(store, job.job_id).frontier] == [0.9]


def test_an_in_flight_priority_survives_the_reload(store):
    job = store.create(_ROOT, CrawlPolicy())
    job.in_flight = [_entry("https://example.test/child", priority=0.9)]
    store.save(job)

    assert [entry.priority for entry in loaded_job(store, job.job_id).in_flight] == [0.9]


def test_a_reloaded_queue_pops_by_priority_and_keeps_the_remaining_order(store, monkeypatch):
    """A dropped priority field reads every entry as a tie, so the pop is FIFO."""
    from crawlutron.service import job_frontier

    monkeypatch.setattr(job_frontier, "BATCH_SIZE", 1)
    urls = [f"https://example.test/p{i}" for i in range(4)]
    job = _job_with_queue(store, urls, [0.0, 0.9, 0.1, 0.5])

    loaded = loaded_job(store, job.job_id)
    batch = pop_frontier(loaded, priority=lambda entry: entry.priority)

    assert [entry.priority for entry in batch] == [0.9]
    assert [entry.priority for entry in loaded.frontier] == [0.0, 0.1, 0.5]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_non_finite_priority_is_refused_by_name(bad):
    with pytest.raises(ValueError, match="priority"):
        FrontierEntry(canonical("https://example.test/page"), 0, bad)


def test_an_unrepresentable_int_priority_is_refused_by_name():
    """10**400 is an int, but not a float: the refusal is named, never OverflowError."""
    with pytest.raises(ValueError, match="priority"):
        FrontierEntry(canonical("https://example.test/page"), 0, 10**400)


def test_a_constructor_priority_is_the_float_the_column_stores():
    """An int priority would digest as ``1`` while the REAL column reads ``1.0``."""
    url = canonical("https://example.test/page")

    entry = FrontierEntry(url, 0, 1)

    assert isinstance(entry.priority, float)
    assert entry.to_dict() == {"url": url.raw, "depth": 0, "priority": 1.0}


@pytest.mark.parametrize("bad", ['"high"', "null", "true", "[0.5]", str(10**400)])
def test_a_malformed_persisted_priority_is_refused_not_coerced(store, bad, caplog):
    """A corrupt priority costs one entry, never the whole job or a default.

    Killer mutant: read the priority outside the refusal arm -- the refusal
    escapes ``normalize_frontier`` and ``store.load`` answers ``None``.
    """
    job = store.create(_ROOT, CrawlPolicy())
    payload = f'[{{"url": "https://example.test/child", "depth": 1, "priority": {bad}}}]'
    with raw_job_row(store) as connection:
        connection.execute("UPDATE crawl_jobs SET in_flight = ? WHERE job_id = ?", (payload, job.job_id))

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert any(record.getMessage() == "frontier_entry_corrupt" for record in caplog.records)


@pytest.mark.parametrize("bad", ["NaN", "Infinity"])
def test_a_non_finite_persisted_priority_is_refused_at_the_parse(store, bad, caplog):
    """A non-finite number never reaches the priority reader: the stored parse refuses it."""
    job = store.create(_ROOT, CrawlPolicy())
    payload = f'[{{"url": "https://example.test/child", "depth": 1, "priority": {bad}}}]'
    with raw_job_row(store) as connection:
        connection.execute("UPDATE crawl_jobs SET in_flight = ? WHERE job_id = ?", (payload, job.job_id))

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert any(record.getMessage() == "job_store_column_corrupt" for record in caplog.records)


def _two_row_job(store):
    return _job_with_queue(store, [_GOOD, _BAD], [0.9, 0.4])


def _corrupt_table_priority(store, job_id: str, priority: object) -> None:
    with raw_job_row(store) as connection:
        connection.execute(
            'UPDATE "crawl_job_frontier" SET priority = ? WHERE job_id = ? AND url = ?',
            (priority, job_id, canonical(_BAD).raw),
        )


def _entry_corrupt_warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage() == "frontier_entry_corrupt"]


def _storage_warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.split(".")[:2] == ["crawlutron", "storage"]]


def _route_reader(store, route: str):
    return store.load if route == "load" else store.reload_state


@pytest.mark.parametrize("bad", _MALFORMED_PRIORITIES)
@pytest.mark.parametrize("route", ["load", "reload-state"])
def test_a_malformed_table_priority_drops_one_entry_not_the_job(store, bad, route, caplog):
    """A corrupt table priority costs one entry, never the whole job or its sibling.

    Killer mutant: validate the priority before ``normalize_frontier``'s refusal
    arm -- the refusal reaches ``_read_row`` and both routes answer ``None``.
    """
    job = _two_row_job(store)
    _corrupt_table_priority(store, job.job_id, bad)
    read = _route_reader(store, route)

    with caplog.at_level(logging.WARNING):
        loaded = read(job.job_id)

    assert loaded is not None, f"{route} answered no row: one corrupt entry lost the job"
    entries = {entry.url: entry for entry in loaded.frontier}
    assert set(entries) == {canonical(_GOOD)}, "the corrupt entry survived or took its sibling"
    assert (entries[canonical(_GOOD)].depth, entries[canonical(_GOOD)].priority) == (1, 0.9)
    assert _entry_corrupt_warnings(caplog) == ["frontier_entry_corrupt"]
    assert [entry.raw for entry in loaded.frontier_removed] == [canonical(_BAD).raw]


def test_a_job_whose_only_frontier_row_is_corrupt_loads_with_an_empty_frontier(store, caplog):
    """Only corrupt row: the job still loads as an empty frontier, one warning, queued deletion."""
    job = _job_with_queue(store, [_BAD], [0.4])
    _corrupt_table_priority(store, job.job_id, "high")

    with caplog.at_level(logging.WARNING):
        loaded = store.load(job.job_id)
    assert loaded is not None
    assert loaded.frontier == []
    assert [entry.raw for entry in loaded.frontier_removed] == [canonical(_BAD).raw]
    assert _entry_corrupt_warnings(caplog) == ["frontier_entry_corrupt"]


async def test_get_job_status_ignores_a_corrupt_frontier_priority_and_stays_quiet(store, caplog):
    """GET /v1/jobs/{id} reads the status plane; a corrupt table priority stays its own entry's cost."""
    with allow_on_loop():
        job = store.create(_ROOT, CrawlPolicy(), owner="key_a")
        seed_frontier(job, [_entry(_GOOD, priority=0.9), _entry(_BAD, priority=0.4)])
        store.save(job)
        _corrupt_table_priority(store, job.job_id, "high")

    async with keyed_jobs_client(store) as client:
        with caplog.at_level(logging.WARNING):
            caplog.clear()
            before = await client.get(f"/v1/jobs/{job.job_id}")
        assert before.status_code == 200, before.text
        body = before.json()
        assert (body["job_id"], body["status"], body["frontier_size"]) == (job.job_id, "pending", 2)
        assert _storage_warnings(caplog) == []

        loaded = await asyncio.to_thread(loaded_job, store, job.job_id)
        await asyncio.to_thread(store.save, loaded)

        with caplog.at_level(logging.WARNING):
            caplog.clear()
            after = await client.get(f"/v1/jobs/{job.job_id}")
        assert after.status_code == 200, after.text
        healed = after.json()
        assert (healed["job_id"], healed["status"], healed["frontier_size"]) == (job.job_id, "pending", 1)
        assert _storage_warnings(caplog) == []


def test_valid_table_priorities_load_every_entry_quietly(store, caplog):
    """All-valid rows are the quiet branch: nothing is dropped or warned."""
    job = _two_row_job(store)

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    entries = {entry.url: (entry.depth, entry.priority) for entry in loaded.frontier}
    assert entries == {canonical(_GOOD): (1, 0.9), canonical(_BAD): (1, 0.4)}
    assert _entry_corrupt_warnings(caplog) == []


def test_the_corrupt_table_row_is_deleted_on_the_next_save(store, caplog):
    """The dropped entry is queued for deletion, so the next save self-heals the row."""
    job = _two_row_job(store)
    _corrupt_table_priority(store, job.job_id, "high")
    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    store.save(loaded)

    assert stored_frontier(store, job.job_id) == [canonical(_GOOD).raw]
    assert [entry.url.raw for entry in loaded_job(store, job.job_id).frontier] == [canonical(_GOOD).raw]


def test_an_absent_persisted_priority_reads_as_zero(store):
    job = store.create(_ROOT, CrawlPolicy())
    with raw_job_row(store) as connection:
        connection.execute(
            "UPDATE crawl_jobs SET in_flight = ? WHERE job_id = ?",
            ('[{"url": "https://example.test/child", "depth": 1}]', job.job_id),
        )

    assert [entry.priority for entry in loaded_job(store, job.job_id).in_flight] == [0.0]


def test_a_zero_priority_is_omitted_from_the_in_flight_json(store):
    """The no-focus bytes are the historical ones: a new key would rewrite every row."""
    job = store.create(_ROOT, CrawlPolicy())
    job.in_flight = [
        _entry("https://example.test/cold", priority=0.0),
        _entry("https://example.test/hot", priority=0.9),
    ]
    store.save(job)

    with raw_job_row(store) as connection:
        raw = connection.execute(
            "SELECT in_flight FROM crawl_jobs WHERE job_id = ?", (job.job_id,)
        ).fetchone()[0]
    expected = [
        {"url": canonical("https://example.test/cold").raw, "depth": 1},
        {"url": canonical("https://example.test/hot").raw, "depth": 1, "priority": 0.9},
    ]
    assert json.loads(raw) == expected
    assert raw == json.dumps(expected, separators=(",", ":"))


def test_a_noop_frontier_save_does_not_resync(store, monkeypatch):
    job = _job_with_queue(store, [f"https://example.test/p{i}" for i in range(3)], [0.0, 0.1, 0.2])
    resyncs: list[str] = []
    monkeypatch.setattr(store._accumulators, "_frontier_resync", resyncs.append)

    store.save(job)

    assert resyncs == []


def _noop_digest_cost(store, job) -> int:
    accumulator = store._accumulators
    before = accumulator.digest_work_bytes()
    store.save(job)
    return accumulator.digest_work_bytes() - before


def test_a_noop_frontier_save_digests_one_entry_not_the_queue(tmp_path):
    """Digest work per no-op save is one item, not O(queue): the tail digest is the pin."""
    small_store = store_on(tmp_path / "small.db")
    large_store = store_on(tmp_path / "large.db")
    try:
        small = _job_with_queue(small_store, [f"https://example.test/s{i}" for i in range(50)], [0.5] * 50)
        large = _job_with_queue(large_store, [f"https://example.test/l{i}" for i in range(500)], [0.5] * 500)
        small_cost = _noop_digest_cost(small_store, small)
        large_cost = _noop_digest_cost(large_store, large)
    finally:
        small_store._conn.close()
        large_store._conn.close()

    assert large_cost <= small_cost + 200, (
        f"no-op frontier digest grew with the queue: {small_cost} bytes at 50 entries, {large_cost} at 500"
    )


def test_the_root_fold_keeps_the_entry_priority(store):
    """The load re-derives the root at depth 0; the priority rides along."""
    job = store.create(_ROOT, CrawlPolicy())
    seed_frontier(job, [_entry(_ROOT, depth=3, priority=0.7)])
    store.save(job)

    assert [(entry.depth, entry.priority) for entry in loaded_job(store, job.job_id).frontier] == [(0, 0.7)]


def test_the_in_flight_fold_keeps_the_entry_priority(store):
    """The kept record is the in_flight one, so its priority is the one kept."""
    job = store.create(_ROOT, CrawlPolicy())
    seed_frontier(job, [_entry("https://example.test/child", depth=1, priority=0.3)])
    job.in_flight = [_entry("https://example.test/child", depth=3, priority=0.8)]
    store.save(job)

    loaded = loaded_job(store, job.job_id)

    assert [(entry.depth, entry.priority) for entry in loaded.in_flight] == [(1, 0.8)]
    assert loaded.frontier == []


def test_a_requeued_entry_keeps_its_priority():
    entry = _entry("https://example.test/page", depth=2, priority=0.9)
    live = CrawlJobState(job_id="requeue", policy=CrawlPolicy())
    context = JobAdmissionContext.create(live.policy, deployment_tier(), None)

    requeue_admitted_pages(live, [entry], context)

    assert [(item.depth, item.priority) for item in live.frontier] == [(2, 0.9)]


async def test_a_transient_retry_requeues_with_its_priority():
    entry = _entry("https://example.test/page", depth=2, priority=0.9)
    live = CrawlJobState(job_id="transient", policy=CrawlPolicy())
    context = JobAdmissionContext.create(live.policy, deployment_tier(), None)

    await absorb_batch(live, [entry], {}, context, {entry.url})

    assert [(item.depth, item.priority) for item in live.frontier] == [(2, 0.9)]


async def test_a_newly_admitted_link_gets_no_priority():
    """No focus policy exists yet, so discovery is the deliberate zero."""
    frontier: list[FrontierEntry] = []

    await admit(
        ["https://example.test/page"],
        frontier=frontier,
        make_entry=lambda link: FrontierEntry(link.normalized_url, link.depth),
    )

    assert [(entry.depth, entry.priority) for entry in frontier] == [(1, 0.0)]
