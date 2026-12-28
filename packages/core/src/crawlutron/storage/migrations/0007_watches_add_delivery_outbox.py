"""Create the watch_deliveries durable outbox table (#2218)."""

from crawlutron.storage.migrations.ddl import table_steps
from crawlutron.storage.migrations.manifest import WATCH_DELIVERIES_SCHEMA

__depends__ = {"0006_watches_seal"}

steps = list(table_steps(WATCH_DELIVERIES_SCHEMA))
