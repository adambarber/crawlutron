"""Create the completed crawl result table (indexes arrive in 0004)."""

from yoyo import step

from crawlutron.storage.migrations.manifest import RESULTS_SCHEMA, create_table_sql

__depends__: set[str] = set()

steps = [step(create_table_sql(RESULTS_SCHEMA), 'DROP TABLE "results"')]
