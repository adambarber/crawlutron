"""Add the ordered chunk table for retained crawl responses."""

from crawlutron.storage.migrations.ddl import table_steps
from crawlutron.storage.migrations.manifest import RESULT_CHUNKS_SCHEMA

__depends__ = {"0002_results_add_owner"}

steps = list(table_steps(RESULT_CHUNKS_SCHEMA))
