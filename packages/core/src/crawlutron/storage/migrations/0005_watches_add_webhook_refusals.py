from crawlutron.storage.migrations.ddl import add_column_step

__depends__ = {"0004_watches_null_ownerless_webhooks"}

# Refused webhook re-admissions, counted per row (#744). The step is guarded by
# ``table_has_column``, so a database already carrying it no-ops the upgrade.
steps = add_column_step("watches", "webhook_refusals INTEGER NOT NULL DEFAULT 0")
