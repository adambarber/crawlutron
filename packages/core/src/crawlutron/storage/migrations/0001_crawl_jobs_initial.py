"""Create the crawl job table (indexes arrive in 0009)."""

from yoyo import step

from crawlutron.storage.migrations.manifest import CRAWL_JOBS_SCHEMA, create_table_sql

__depends__: set[str] = set()

steps = [step(create_table_sql(CRAWL_JOBS_SCHEMA), 'DROP TABLE "crawl_jobs"')]
