"""EXPLAIN QUERY PLAN proof that the #1027 indexes serve the queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store import JobStatus, JobStore
from crawlutron.storage.migrations.manifest import CRAWL_JOBS_SCHEMA
from crawlutron.storage.safe_db import txn_read
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, deployment_tier

LIST_SQL = (
    "SELECT job_id FROM crawl_jobs WHERE 1=1 AND deleted_at IS NULL "
    "ORDER BY created_at DESC, job_id DESC LIMIT 100"
)
ACTIVE_SQL = "SELECT count(*) FROM crawl_jobs WHERE owner = ? AND status IN (?, ?) AND deleted_at IS NULL"
COUNT_SQL = "SELECT count(*) FROM crawl_jobs WHERE 1=1 AND deleted_at IS NULL"


def _plan(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> str:
    with txn_read(conn, owner="test.indexes.explain"):
        return " | ".join(str(row[3]) for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall())


def _make_store(tmp_path: Path) -> tuple[JobStore, Path]:
    db_path = tmp_path / "jobs.db"
    store: JobStore = JobStore(db_path, policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())
    for index in range(60):
        owner = f"caller-{index % 4}"
        status = (
            JobStatus.PENDING if index % 3 == 0 else JobStatus.RUNNING if index % 3 == 1 else JobStatus.PAUSED
        )
        job = store.create("http://example.test/", CrawlPolicy(), owner=owner)
        job.status = status
        store.save(job)
    store.close()
    return store, db_path


def test_listing_uses_index_without_temp_b_tree(tmp_path: Path) -> None:
    _, db_path = _make_store(tmp_path)
    conn = sqlite3.connect(db_path)
    try:
        plan = _plan(conn, LIST_SQL)
        assert "crawl_jobs_listing" in plan, plan
        assert "USE TEMP B-TREE" not in plan, plan
    finally:
        conn.close()


def test_active_count_uses_owner_index(tmp_path: Path) -> None:
    _, db_path = _make_store(tmp_path)
    conn = sqlite3.connect(db_path)
    try:
        plan = _plan(
            conn,
            ACTIVE_SQL,
            ("caller-1", JobStatus.PENDING.value, JobStatus.RUNNING.value),
        )
        assert "crawl_jobs_owner" in plan, plan
        assert "SEARCH" in plan, plan
    finally:
        conn.close()


def test_count_jobs_uses_covering_index(tmp_path: Path) -> None:
    _, db_path = _make_store(tmp_path)
    conn = sqlite3.connect(db_path)
    try:
        plan = _plan(conn, COUNT_SQL)
        assert "crawl_jobs_listing" in plan or "crawl_jobs_owner" in plan, plan
        assert "SEARCH" in plan or "SCAN crawl_jobs USING COVERING INDEX" in plan, plan
    finally:
        conn.close()


def test_declared_indexes_match_the_schema() -> None:
    names = {index.name for index in CRAWL_JOBS_SCHEMA.indexes}
    assert names == {"crawl_jobs_listing", "crawl_jobs_owner"}, names
