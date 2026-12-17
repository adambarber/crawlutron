"""A runner tick reads the queue's head window and persists only its delta.

The measured baseline (issue #2101): a tick over N rows wrote about 2N
statements. These rows pin the windowed read and the O(batch) write.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.service.job_frontier import BATCH_SIZE, pop_frontier
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStore
from tests._job_store_doubles import stored_frontier
from tests._policy_factories import canonical
from tests._policy_factories import job_store as store_on

#: Statement shapes this module counts: the full-table resync and the tail write.
_RESYNC_PREFIX = 'DELETE FROM "crawl_job_frontier" WHERE job_id ='
_TAIL_INSERT = 'INSERT OR REPLACE INTO "crawl_job_frontier"'
_PROJECTION = "SELECT url, depth, priority FROM"


def _resyncs(statements: list[str]) -> list[str]:
    """The whole-queue delete (a row delete carries an ``AND url`` beside it)."""
    return [s for s in statements if s.startswith(_RESYNC_PREFIX) and "AND url" not in s]


def _tail_inserts(statements: list[str]) -> list[str]:
    return [s for s in statements if s.startswith(_TAIL_INSERT)]


@contextmanager
def _traced_store(db_path, statements: list[str]) -> Generator[JobStore, None, None]:
    """A store whose own connection appends every statement it runs.

    Tracing the constructed connection needs no patching, and every child-table
    write goes through it, so the count is the tick's real statement volume.
    """
    store = store_on(db_path / "jobs.db")
    store._conn.set_trace_callback(statements.append)
    try:
        yield store
    finally:
        store.close()


def _queued_job(store: JobStore, size: int, *, max_pages: int | None = None) -> CrawlJobState:
    """A whole-site job holding one seeded row plus ``size`` queued urls."""
    policy = (
        CrawlPolicy() if max_pages is None else CrawlPolicy(limits=CrawlPolicyLimits(max_pages=max_pages))
    )
    job = store.create("https://example.com/", policy)
    job.frontier.extend(
        FrontierEntry(url=canonical(f"https://example.com/p{i}"), depth=1) for i in range(size)
    )
    store.save(job)
    return job


def _reattach(state: CrawlJobState) -> CrawlJobState:
    """The runner's reattach (job_runner.py:190,224): a ``replace`` of the row fields.

    The window contract must survive it: the reload-seeded identity lives in the
    accumulators keyed by job_id, and the state's window flag rides the replace.
    """
    return replace(state, results=list(state.results), visited=state.visited, visited_mark=state.visited_mark)


def _windowed_state(store: JobStore, job_id: str) -> CrawlJobState:
    """Reload one job's windowed head and reattach it for a tick."""
    reloaded = store.reload_state(job_id, frontier_limit=BATCH_SIZE)
    assert reloaded is not None
    return _reattach(reloaded)


@contextmanager
def _traced_queue(tmp_path, *, count: int = 300, max_pages: int = 5):
    """A traced store with one queued job, its statements, and the job."""
    statements: list[str] = []
    with _traced_store(tmp_path, statements) as store:
        yield store, _queued_job(store, count, max_pages=max_pages), statements


def _tick(store: JobStore, job_id: str, statements: list[str]) -> tuple[CrawlJobState, list[FrontierEntry]]:
    """One runner tick: windowed reload, reattach, pop, save, counting the save only."""
    state = _windowed_state(store, job_id)
    batch = pop_frontier(state)
    statements.clear()
    store.save(state)
    return state, batch


def test_a_windowed_queue_replaced_by_a_shorter_one_resyncs(tmp_path):
    """A shorter live window with no removal log is a replacement, not a pop.

    Killer mutant: skipping the shrink resync leaves the tail rows already written,
    so the reload still serves URLs the live queue dropped.
    """
    with _traced_store(tmp_path, []) as store:
        job = _queued_job(store, 40)
        state, _batch = _tick(store, job.job_id, [])
        drained = len(stored_frontier(store, job.job_id))
        # Grow the window by four rows so the mark covers them in the table.
        state.frontier.extend(
            FrontierEntry(url=canonical(f"https://example.com/g{i}"), depth=1) for i in range(4)
        )
        store.save(state)
        assert len(stored_frontier(store, job.job_id)) == drained + 4

        # A wholesale replacement inside the window: no removal is logged.
        state.frontier = type(state.frontier)(list(state.frontier)[:2])
        store.save(state)

        assert len(stored_frontier(store, job.job_id)) == 2, "the shrink left stale rows behind"


def test_the_reload_reads_only_the_head_window(tmp_path):
    """The batch is one loader window: 201 rows queued, BATCH_SIZE rows read.

    The trace pins the LIMIT: a reader that fetches every row and slices after
    the fact would pass the length check while still reading the whole table.
    """
    statements: list[str] = []
    with _traced_store(tmp_path, statements) as store:
        job = _queued_job(store, 200)
        statements.clear()

        windowed = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)

        assert windowed is not None
        assert len(windowed.frontier) == BATCH_SIZE
        assert windowed.frontier_windowed is True
        assert len(stored_frontier(store, job.job_id)) == 201  # the seeded root plus 200
        reads = [
            s
            for s in statements
            if "crawl_job_frontier" in s and "depth" in s and s.lstrip().upper().startswith("SELECT")
        ]
        assert reads, "the reload issued no frontier row read at all"
        assert all("LIMIT" in statement for statement in reads), reads


def test_a_reload_without_a_limit_still_reads_the_whole_queue(tmp_path):
    """The window belongs to the runner's batch read; every other reader is whole."""
    with _traced_store(tmp_path, []) as store:
        job = _queued_job(store, 20)

        whole = store.reload_state(job.job_id)

        assert whole is not None
        assert len(whole.frontier) == 21
        assert whole.frontier_windowed is False


def test_the_window_is_the_queue_prefix(tmp_path):
    """The window is a prefix of the same queue, never a reordered selection."""
    with _traced_store(tmp_path, []) as store:
        job = _queued_job(store, 40)

        windowed = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)
        whole = store.load(job.job_id)

        assert windowed is not None and whole is not None
        assert windowed.frontier == whole.frontier[:BATCH_SIZE]


def test_a_windowed_pop_and_save_reconciles_by_the_removal_log(tmp_path):
    """A pop is a deletion the log names: no DELETE-all and no INSERT-all follows."""
    statements: list[str] = []
    with _traced_store(tmp_path, statements) as store:
        job = _queued_job(store, 200)

        _state, batch = _tick(store, job.job_id, statements)

        assert len(batch) == BATCH_SIZE
        assert not _resyncs(statements), "the tick fell back to the delete-all resync"
        assert not _tail_inserts(statements), "the tick re-inserted queue rows it did not add"


def test_the_reload_reads_the_row_payloads_of_the_window_only(tmp_path):
    """The read's digest work scales with the window, not with the queue.

    Eight window rows against a 201-row queue, with the whole-read control doing
    every row; the killer mutant is the unwindowed read, which decodes all 201.
    """
    with _traced_store(tmp_path, []) as store:
        job = _queued_job(store, 200)

        before = store._accumulators.digest_work_bytes()
        windowed = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)
        window_bytes = store._accumulators.digest_work_bytes() - before

        before = store._accumulators.digest_work_bytes()
        whole = store.load(job.job_id)
        whole_bytes = store._accumulators.digest_work_bytes() - before

        assert windowed is not None and len(windowed.frontier) == BATCH_SIZE
        assert whole is not None and len(whole.frontier) == 201
        assert window_bytes * 20 < whole_bytes, (
            f"the windowed read did {window_bytes} digest bytes against {whole_bytes} for the whole queue"
        )


def test_the_stored_queue_after_a_tick_is_the_full_queue_minus_the_batch(tmp_path):
    """Byte-identical table content: the delta must equal a whole-queue rewrite."""
    with _traced_store(tmp_path, []) as store:
        job = _queued_job(store, 120)
        before = stored_frontier(store, job.job_id)

        _state, batch = _tick(store, job.job_id, [])

        popped = [entry.url.raw for entry in batch]
        assert stored_frontier(store, job.job_id) == before[len(popped) :]


def test_a_tick_write_does_not_scale_with_the_queue(tmp_path):
    """The headline red: tick statement count is flat across 250 -> 2000 rows.

    The control beside it is the full-load path, whose count must grow with the
    queue: without the control a counter that never moved would pass this row too.
    """
    windowed: dict[int, int] = {}
    whole: dict[int, int] = {}
    for size in (250, 500, 1000, 2000):
        statements: list[str] = []
        with _traced_store(tmp_path / f"w{size}", statements) as store:
            job = _queued_job(store, size)
            _tick(store, job.job_id, statements)
        windowed[size] = len(statements)

        control: list[str] = []
        with _traced_store(tmp_path / f"f{size}", control) as control_store:
            control_job = _queued_job(control_store, size)
            reloaded = control_store.reload_state(control_job.job_id)
            assert reloaded is not None
            state = _reattach(reloaded)
            pop_frontier(state)
            control.clear()
            control_store.save(state)
        whole[size] = len(control)

    assert windowed[2000] == windowed[250], (
        f"the tick write still scales with the queue: {windowed} statements by size"
    )
    assert windowed[250] < 40, f"a windowed tick sent {windowed[250]} statements"
    assert whole[2000] > 4 * whole[250], f"the full-load control did not scale: {whole}"


def test_an_append_beyond_the_window_lands_at_the_tail(tmp_path):
    """Admission appends after a pop: the new urls are written once, in order."""
    statements: list[str] = []
    with _traced_store(tmp_path, statements) as store:
        job = _queued_job(store, 50)

        state = _windowed_state(store, job.job_id)
        batch = pop_frontier(state)
        fresh = [FrontierEntry(url=canonical(f"https://example.com/new{i}"), depth=2) for i in range(3)]
        state.frontier.extend(fresh)
        stored_before = stored_frontier(store, job.job_id)
        statements.clear()

        store.save(state)

        popped = [entry.url.raw for entry in batch]
        expected = stored_before[len(popped) :] + [entry.url.raw for entry in fresh]
        assert stored_frontier(store, job.job_id) == expected
        assert len(_tail_inserts(statements)) == 3


def test_a_truncating_tick_clears_the_whole_queue_in_one_delete(tmp_path):
    """The page cap drops every queued row: one DELETE-all, not a per-row delete."""
    with _traced_queue(tmp_path) as (store, job, statements):
        state, _batch = _tick(store, job.job_id, statements)

        assert stored_frontier(store, job.job_id) == []
        assert state.stats["cap_truncated"] == 1
        assert len(_resyncs(statements)) == 1
        assert not _tail_inserts(statements), "a cleared queue rewrote rows"


def _truncating_ranked_tick(store: JobStore, job_id: str, statements: list[str]) -> CrawlJobState:
    """A whole reload whose pop hits the cap with a focus ordering active.

    A ranker is never handed a window, so this is the shape the runner uses: the
    whole queue in memory, ranked, then cut by the page capacity.
    """
    reloaded = store.reload_state(job_id)
    assert reloaded is not None
    state = _reattach(reloaded)
    assert len(pop_frontier(state, priority=lambda entry: -float(entry.depth))) == 5
    statements.clear()
    store.save(state)
    return state


def test_a_priority_truncating_tick_clears_the_queue_past_the_batch(tmp_path):
    """A focus-ordered cap drop empties the table too, including rows past the batch.

    That path resets the mark to zero, so only the whole-queue DELETE clears the
    292 rows the batch never selected; the killer mutant drops it and they survive.
    """
    with _traced_queue(tmp_path) as (store, job, statements):
        state = _truncating_ranked_tick(store, job.job_id, statements)

        assert state.stats["cap_truncated"] == 1
        assert stored_frontier(store, job.job_id) == [], "the truncation left the queue's unseen tail"
        assert len(_resyncs(statements)) == 1


def test_a_spent_cap_on_a_windowed_load_clears_the_whole_queue(tmp_path):
    """Capacity already spent: the pop returns nothing and the table empties.

    A real second tick: the first batch is marked visited, so the next windowed
    pop finds no room and must drop every remaining row, seen or not.
    """
    with _traced_queue(tmp_path, max_pages=BATCH_SIZE) as (store, job, statements):
        first = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)
        assert first is not None
        state = _reattach(first)
        state.visited.update({entry.url: None for entry in pop_frontier(state)})
        store.save(state)

        later = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)
        assert later is not None, "the second tick read no row"
        # The runner keeps its own visited set in memory; the reload carries the row
        # and the queue window only, so the spent-cap state is the two merged.
        windowed = replace(_reattach(later), visited=state.visited, visited_mark=state.visited_mark)
        statements.clear()

        assert pop_frontier(windowed) == []
        store.save(windowed)

        assert windowed.stats["cap_truncated"] == 1
        assert stored_frontier(store, job.job_id) == []
        assert len(_resyncs(statements)) == 1


def test_pause_and_restart_keep_the_in_flight_rows_and_the_queue(tmp_path):
    """Pause and restart read in_flight off the row: a windowed save keeps it.

    A resumed tick must re-pop the parked batch before any queued row, and the
    queue beyond the window must still be there.
    """
    with _traced_store(tmp_path, []) as store:
        job = _queued_job(store, 100)
        state = _windowed_state(store, job.job_id)
        batch = pop_frontier(state)
        state.in_flight = list(batch)
        store.save(state)

        resumed = store.reload_state(job.job_id, frontier_limit=BATCH_SIZE)
        assert resumed is not None
        assert resumed.in_flight == batch
        assert len(stored_frontier(store, job.job_id)) == 101 - len(batch), "the pause save ate the tail"
        assert pop_frontier(resumed) == batch, "a restarted tick did not re-pop the parked batch first"
