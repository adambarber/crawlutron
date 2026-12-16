from crawlutron.storage.migrations.ddl import table_steps
from crawlutron.storage.migrations.manifest import COORDINATION_COOKIES_SEAL_SCHEMA
from crawlutron.storage.migrations.runner import migration_step as step

__depends__ = {"0001_coordination_cookies_initial"}

# The seal marker table plus its pending row: the boot pass stamps sealed_at, and
# a missing row is a deleted marker rather than an unsealed store.
steps = [
    *table_steps(COORDINATION_COOKIES_SEAL_SCHEMA),
    step('INSERT INTO "cookie_seal" ("sealed_at") VALUES (NULL)', 'DELETE FROM "cookie_seal"'),
]
