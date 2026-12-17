"""Persist the bounded policy manifest accumulated by a job."""

from crawlutron.storage.migrations.ddl import add_column_step

__depends__ = {"0010_crawl_jobs_add_frontier_priority"}

steps = add_column_step("crawl_jobs", "policy_manifest TEXT")
