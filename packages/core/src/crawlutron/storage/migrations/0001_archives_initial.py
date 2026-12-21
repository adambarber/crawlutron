"""Create the durable archive manifest, page index, and payload tables."""

from crawlutron.storage.migrations.ddl import table_steps
from crawlutron.storage.migrations.manifest import (
    CRAWL_ARCHIVE_PAGES_SCHEMA,
    CRAWL_ARCHIVE_PAYLOADS_SCHEMA,
    CRAWL_ARCHIVES_SCHEMA,
)

__depends__: set[str] = set()

steps = [
    *table_steps(CRAWL_ARCHIVES_SCHEMA),
    *table_steps(CRAWL_ARCHIVE_PAGES_SCHEMA),
    *table_steps(CRAWL_ARCHIVE_PAYLOADS_SCHEMA),
]
