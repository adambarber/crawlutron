from crawlutron.storage.migrations.ddl import table_steps
from crawlutron.storage.migrations.manifest import WATCHES_SEAL_SCHEMA

__depends__ = {"0005_watches_add_webhook_refusals"}

# The seal marker table: the writing store fills it once, after it has re-sealed
# every plaintext webhook target. Rollback drops it, so the era can be re-entered.
steps = table_steps(WATCHES_SEAL_SCHEMA)
