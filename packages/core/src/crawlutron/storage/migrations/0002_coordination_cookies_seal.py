from crawlutron.storage.migrations.ddl import table_steps
from crawlutron.storage.migrations.manifest import COORDINATION_COOKIES_SEAL_SCHEMA

__depends__ = {"0001_coordination_cookies_initial"}

# The seal marker table: the writing store fills it once, after it has re-sealed
# every pre-encryption row. Rollback drops it, so the era can be re-entered.
steps = table_steps(COORDINATION_COOKIES_SEAL_SCHEMA)
