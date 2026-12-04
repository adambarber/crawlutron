"""Add the crawl_jobs listing and per-caller indexes (issue #1027)."""

from yoyo import step

from crawlutron.storage.migrations.manifest import CRAWL_JOBS_SCHEMA, create_index_sql

__depends__ = {"0008_crawl_jobs_add_generation"}

steps = [
    step(create_index_sql(CRAWL_JOBS_SCHEMA, index), f'DROP INDEX "{index.name}"')
    for index in CRAWL_JOBS_SCHEMA.indexes
]
