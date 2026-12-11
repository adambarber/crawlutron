"""Corrupt job rows load as None, and the warning names escaped values."""

import logging
import pathlib
import sqlite3
import tempfile

from crawlutron.models.crawl_policy import CrawlPolicy
from tests._job_harnesses import make_crawled_job_store, make_job_store, raw_job_row
from tests._log_sink import ESCAPED_FIELD, HOSTILE_FIELD


class TestJobStoreCorruptRow:
    def test_job_store_load_corrupt_row(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = make_job_store(tmpdir)
            job = store.create("http://example.com/", CrawlPolicy())
            # Corrupt the policy JSON in the database
            conn = sqlite3.connect(str(pathlib.Path(tmpdir) / "jobs.db"))
            conn.execute("UPDATE crawl_jobs SET policy = ? WHERE job_id = ?", ("invalid json{", job.job_id))
            conn.commit()
            conn.close()
            # Load should catch the JSON decode error and return None
            result = store.load(job.job_id)
            assert (result) is None


def test_load_missing_returns_none_no_warning(tmp_path, caplog):
    store = make_job_store(tmp_path)
    with caplog.at_level(logging.WARNING):
        assert store.load("does-not-exist") is None
    assert not any("job_store_load_corrupt" in r.message for r in caplog.records)


def test_load_logs_warning_on_corruption(tmp_path, caplog):
    store = make_job_store(tmp_path)
    # A job whose stored page history is not valid JSON, written directly to
    # the store's own file (the validated API refuses this shape).
    with raw_job_row(store) as connection:
        connection.execute(
            """
            INSERT INTO crawl_jobs
            (job_id, root_url, policy, status,
             created_at, updated_at, error, stats)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "corrupt-id",
                "http://example.com/",
                "{}",
                "pending",
                0.0,
                0.0,
                None,
                "{}",
            ),
        )
        connection.execute(
            'INSERT INTO "crawl_job_results" (job_id, seq, payload) VALUES (?, ?, ?)',
            ("corrupt-id", 0, "{not valid json"),
        )
    with caplog.at_level(logging.WARNING):
        assert store.load("corrupt-id") is None
    assert any("job_store_load_corrupt" in r.message for r in caplog.records)


def test_load_corruption_escapes_the_requested_id_and_error(tmp_path, caplog):
    """Kills the mutant that logs the malformed row's id and parse error raw."""
    store = make_job_store(tmp_path)
    with raw_job_row(store) as connection:
        connection.execute(
            """
            INSERT INTO crawl_jobs
            (job_id, root_url, policy, status,
             created_at, updated_at, error, stats)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (HOSTILE_FIELD, "http://example.com/", "{}", "bad-status\nFORGED", 0.0, 0.0, None, "{}"),
        )
    with caplog.at_level(logging.WARNING):
        assert store.load(HOSTILE_FIELD) is None
    record = next(r for r in caplog.records if r.getMessage() == "job_store_load_corrupt")
    assert record.__dict__["job_id"] == ESCAPED_FIELD
    assert "\n" not in record.__dict__["error"]
    assert "\\n" in record.__dict__["error"]


def test_a_nonfinite_table_row_does_not_escape_save_and_the_table_resyncs(tmp_path, caplog):
    """Kills the mutant that drops the save-side net: the refusal escaped save().

    Base admitted the row, the digest mismatched and the table resynced; the JSON
    door refuses it now, so the save logs the refusal and still resyncs from live.
    """
    store, job = make_crawled_job_store(tmp_path, 1)
    try:
        with raw_job_row(store) as connection:
            connection.execute(
                'UPDATE "crawl_job_results" SET payload = ? WHERE job_id = ?',
                ('{"n": Infinity}', job.job_id),
            )
        with caplog.at_level(logging.WARNING):
            store.save(job)
        healed = store.load(job.job_id)
        assert healed is not None and healed.results == job.results
    finally:
        store.close()
    assert any("job_store_save_corrupt" in r.message for r in caplog.records)


def test_a_nonfinite_frontier_row_does_not_escape_save_and_the_table_resyncs(tmp_path, caplog):
    """Kills the mutant that drops the frontier branch of the save-side net.

    The priority refusal escaped ``save()``; netted, the raw text digests unlike
    any live entry and the mismatch resyncs the frontier from the live queue.
    """
    store, job = make_crawled_job_store(tmp_path, 1)
    try:
        with raw_job_row(store) as connection:
            connection.execute(
                'UPDATE "crawl_job_frontier" SET priority = ? WHERE job_id = ?',
                ("x", job.job_id),
            )
        with caplog.at_level(logging.WARNING):
            store.save(job)
        healed = store.load(job.job_id)
        assert healed is not None and healed.frontier == job.frontier
    finally:
        store.close()
    refusal = next(r for r in caplog.records if r.getMessage() == "job_store_save_corrupt")
    assert "priority" in refusal.__dict__["error"]


def test_a_nonobject_result_payload_loads_none(tmp_path, caplog):
    """Kills the mutant that drops the object guard: a list row would load as history."""
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        with raw_job_row(store) as connection:
            connection.execute(
                'INSERT INTO "crawl_job_results" (job_id, seq, payload) VALUES (?, ?, ?)',
                (job.job_id, 0, "[1, 2]"),
            )
        with caplog.at_level(logging.WARNING):
            assert store.load(job.job_id) is None
    finally:
        store.close()
    assert any("job_store_load_corrupt" in r.message for r in caplog.records)


def test_a_nonfinite_result_payload_is_refused_by_the_json_door(tmp_path, caplog):
    """Kills the mutant that keeps bare json.loads (Infinity admitted) and the one
    that drops the ParseRefused arm (the refusal escapes instead of loading None)."""
    store = make_job_store(tmp_path)
    try:
        job = store.create("http://example.com/", CrawlPolicy())
        with raw_job_row(store) as connection:
            connection.execute(
                'INSERT INTO "crawl_job_results" (job_id, seq, payload) VALUES (?, ?, ?)',
                (job.job_id, 0, '{"url": "http://example.com/", "n": Infinity}'),
            )
        with caplog.at_level(logging.WARNING):
            assert store.load(job.job_id) is None
    finally:
        store.close()
    assert any("job_store_load_corrupt" in r.message for r in caplog.records)
