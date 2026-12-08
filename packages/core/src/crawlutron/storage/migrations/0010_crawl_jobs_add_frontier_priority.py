"""Persist each frontier entry's focus priority beside it."""

from crawlutron.storage.migrations.ddl import add_column_step

__depends__ = {"0009_crawl_jobs_add_indexes"}

steps = add_column_step("crawl_job_frontier", "priority REAL NOT NULL DEFAULT 0")
