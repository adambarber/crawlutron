"""The store's recorded state is written by the transaction that decided it.

A tombstone that resurrects, a rejected save that looks accepted, an accumulator
that outlives its transaction: the in-memory view and the table disagree.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import RowWriteRefused
from tests._job_harnesses import make_job_store, seed_frontier
from tests._job_store_doubles import frontier


def _now_past() -> float:
    """A sweep clock one second past a tombstone written now."""
    return time.time() + 1.0


def test_creating_a_job_on_a_tombstoned_id_raises_the_row_refusal(tmp_path):
    """A create must never return a phantom state for a row the fence refused."""
    store = make_job_store(tmp_path)
    try:
        job = store.create_single_shot("tombstoned-id", "http://example.com/", CrawlPolicy())
        assert store.delete(job.job_id) is True

        with pytest.raises(RowWriteRefused, match="tombstoned-id") as refused:
            store.create_single_shot(job.job_id, "http://example.com/", CrawlPolicy())
        assert refused.value.tombstoned is True
        with pytest.raises(RowWriteRefused) as whole_site_refused:
            store.create("http://example.com/", CrawlPolicy(), job_id=job.job_id)
        assert whole_site_refused.value.tombstoned is True

        assert store.load(job.job_id) is None, "the refusal must not resurrect the deleted row"
        with closing(sqlite3.connect(store.db_path)) as conn:
            row = conn.execute("SELECT deleted_at FROM crawl_jobs WHERE job_id = ?", (job.job_id,)).fetchone()
        assert row is not None and row[0] is not None, "the tombstone must survive the refusal"
    finally:
        store.close()


def test_a_reaped_job_is_not_resurrected_by_a_stale_save(tmp_path):
    """A delete that silently un-deletes is worse than a delete that fails.

    The reap removes the row; the stale save's INSERT branch had no fence, so
    the next save brought the job back as a fresh PENDING row.
    """
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        stale = store.load(job.job_id)
        assert stale is not None
        assert store.delete(job.job_id) is True
        assert store.reap_tombstones(grace_seconds=0.0, now=_now_past()) == 1

        assert store.save(stale) is False

        assert store.load(job.job_id) is None
        assert store.count_jobs() == 0
    finally:
        store.close()


def test_a_tombstoned_row_refuses_a_stale_save_visibly(tmp_path):
    """Before the reap the fence holds; the caller still learns the save was refused."""
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        stale = store.load(job.job_id)
        assert stale is not None
        stale.results = [{"url": "http://example.com/a", "status": "success"}]
        assert store.delete(job.job_id) is True

        assert store.save(stale) is False

        assert store.load(job.job_id) is None
        with closing(sqlite3.connect(store.db_path)) as conn:
            assert (
                conn.execute(
                    'SELECT count(*) FROM "crawl_job_results" WHERE job_id = ?', (job.job_id,)
                ).fetchone()[0]
                == 0
            ), "a tombstoned row must not collect accumulator writes"
    finally:
        store.close()


def test_the_statement_itself_refuses_a_tombstoned_row(tmp_path, monkeypatch):
    """The fence lives in the SQL as well as the pre-check, or it lives in one caller.

    ``_may_write`` is the pre-check; a save path that skipped it would resurrect
    the row if the statement did not refuse a tombstone on its own.
    """
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        stale = store.load(job.job_id)
        assert stale is not None
        assert store.delete(job.job_id) is True
        monkeypatch.setattr(type(store), "_may_write", lambda _self, _job: True)

        assert store.save(stale) is False, "the statement must refuse the tombstoned row"

        assert store.load(job.job_id) is None
    finally:
        store.close()


def test_a_rejected_save_reports_that_it_did_not_land(tmp_path):
    """The CAS verdict was computed and thrown away: a lost write looked accepted."""
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        winner = store.load(job.job_id)
        loser = store.load(job.job_id)
        assert winner is not None and loser is not None
        winner.stats["total_crawled"] = 1
        assert store.save(winner) is True

        loser.stats["total_crawled"] = 99
        assert store.save(loser) is False, "a stale generation must report its loss"

        loaded = store.load(job.job_id)
        assert loaded is not None
        assert loaded.stats["total_crawled"] == 1
    finally:
        store.close()


def test_an_accepted_save_reports_that_it_landed(tmp_path):
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        assert store.save(job) is True
    finally:
        store.close()


def test_a_reused_job_id_does_not_inherit_the_reaped_jobs_table_view(tmp_path):
    """The reap drops the rows; the table view a store seeded must drop with them.

    The reborn job's one page matches the stale head the surviving view names, so
    the append path reads it as persisted and a save that returns True drops it.
    """
    writer = make_job_store(tmp_path)
    store = make_job_store(tmp_path)
    try:
        job_id = "reused-table-view"
        original = writer.create_single_shot(job_id, "http://example.com/a", CrawlPolicy())
        original.results = [
            {"url": "http://example.com/a", "status": "success"},
            {"url": "http://example.com/b", "status": "success"},
            {"url": "http://example.com/c", "status": "success"},
        ]
        assert writer.save(original) is True

        seeded = store.load(job_id)
        assert seeded is not None
        assert store.save(seeded) is True

        assert store.delete(job_id) is True
        assert store.reap_tombstones(grace_seconds=0.0, now=_now_past()) == 1

        reborn = store.create_single_shot(job_id, "http://example.com/a", CrawlPolicy())
        reborn.results = [{"url": "http://example.com/a", "status": "success"}]
        assert store.save(reborn) is True, "the reborn row is a first write, not a refusal"

        loaded = store.load(job_id)
        assert loaded is not None
        assert [entry["url"] for entry in loaded.results] == ["http://example.com/a"]
    finally:
        store.close()
        writer.close()


def test_set_status_with_claim_now_still_requires_the_owner(tmp_path):
    """``require_owner`` was silently dropped whenever ``claim_now`` was supplied."""
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        assert store.set_status(job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)
        assert store.claim_running(job.job_id, "owner", now=1000.0)

        moved = store.set_status(
            job.job_id,
            JobStatus.PAUSED,
            expected=JobStatus.RUNNING,
            claimed_by="intruder",
            claim_now=1001.0,
            require_owner=True,
        )

        assert moved is False, "a non-owner token must not move the status"
        loaded = store.load(job.job_id)
        assert loaded is not None
        assert loaded.status == JobStatus.RUNNING
    finally:
        store.close()


def test_a_refused_save_does_not_advance_the_in_memory_generation(tmp_path):
    """The generation is the in-memory half of a write the row fence refused.

    The refused save leaves the row and child tables untouched, so the loser must
    stay refused rather than look like a landing.
    """
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        winner = store.load(job.job_id)
        loser = store.load(job.job_id)
        assert winner is not None and loser is not None
        winner.stats["total_crawled"] = 1
        assert store.save(winner) is True
        before = loser.generation

        assert store.save(loser) is False

        assert loser.generation == before, "a refused save claimed the generation it never wrote"
    finally:
        store.close()


def test_a_refused_stale_save_leaves_completed_results_untouched(tmp_path):
    """A stale save refused by the fence must not overwrite the winner's results."""
    store = make_job_store(tmp_path)
    try:
        created = store.create_single_shot("race", "https://example.test/", CrawlPolicy())
        first = store.load(created.job_id)
        stale = store.load(created.job_id)
        if first is None or stale is None:
            raise AssertionError("single-shot row or its snapshots did not load")
        first.results = [{"url": "https://example.test/", "status": "success", "winner": True}]
        first.stats["total_crawled"] = 1
        assert store.save(first) is True
        assert store.set_status(created.job_id, JobStatus.COMPLETED, expected=JobStatus.PENDING) is True
        stale.results = [{"url": "https://example.test/", "status": "success", "loser": True}]
        stale.stats["total_crawled"] = 99
        assert store.save(stale) is False
        final = store.load(created.job_id)
        assert final is not None
        assert final.status is JobStatus.COMPLETED
        assert final.results == [{"url": "https://example.test/", "status": "success", "winner": True}]
        assert final.stats["total_crawled"] == 1
    finally:
        store.close()


def test_a_save_keeps_the_frontier_after_a_peer_appended(tmp_path):
    """A control: the ordinary save path still lands its frontier delta."""
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        seed_frontier(job, frontier(["http://example.com/page2"]))
        assert store.save(job) is True
        loaded = store.load(job.job_id)
        assert loaded is not None
        assert [entry.url.raw for entry in loaded.frontier] == ["http://example.com/page2"]
    finally:
        store.close()
