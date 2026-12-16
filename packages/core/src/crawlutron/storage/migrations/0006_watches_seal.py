from crawlutron.storage.migrations.ddl import table_steps
from crawlutron.storage.migrations.manifest import WATCHES_SEAL_SCHEMA
from crawlutron.storage.migrations.runner import migration_step as step

__depends__ = {"0005_watches_add_webhook_refusals"}

# The seal marker table plus its pending row: the boot pass stamps sealed_at, and
# a missing row is a deleted marker rather than an unsealed store.
steps = [
    *table_steps(WATCHES_SEAL_SCHEMA),
    step('INSERT INTO "watch_seal" ("sealed_at") VALUES (NULL)', 'DELETE FROM "watch_seal"'),
]
