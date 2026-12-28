"""Declared store schemas and the DDL rendered from that declaration.

Schema declarations live in manifest_schemas.py; this module renders their DDL.
"""

from __future__ import annotations

from crawlutron.storage.migrations.manifest_schemas import (
    CALLER_KEYS_SCHEMA,
    COMPANION_SCHEMAS,
    COORDINATION_COOKIES_SCHEMA,
    COORDINATION_COOKIES_SEAL_SCHEMA,
    COORDINATION_COUNTERS_SCHEMA,
    COORDINATION_SYNC_SLOTS_SCHEMA,
    COORDINATION_THROTTLE_BUCKETS_SCHEMA,
    CRAWL_ARCHIVE_PAGES_SCHEMA,
    CRAWL_ARCHIVE_PAYLOADS_SCHEMA,
    CRAWL_ARCHIVES_SCHEMA,
    CRAWL_JOB_FRONTIER_SCHEMA,
    CRAWL_JOB_RESULTS_SCHEMA,
    CRAWL_JOB_VISITED_SCHEMA,
    CRAWL_JOBS_SCHEMA,
    CRAWL_SPILL_LEASES_SCHEMA,
    CRAWL_SPILLS_SCHEMA,
    CURRENT_SCHEMAS,
    INT64_EXCLUSIVE_BOUND,
    KEY_ADMIN_EVENTS_SCHEMA,
    LEGACY_COLUMNS,
    MIGRATION_IDS,
    MIGRATION_SEQUENCES,
    RESULT_CHUNKS_SCHEMA,
    RESULT_TOTALS_SCHEMA,
    RESULTS_SCHEMA,
    WATCH_DELIVERIES_SCHEMA,
    WATCHES_SCHEMA,
    WATCHES_SEAL_SCHEMA,
    ColumnSchema,
    IndexSchema,
    StoreSchema,
    TableSchema,
)



_REEXPORTS = (
    CALLER_KEYS_SCHEMA,
    COMPANION_SCHEMAS,
    COORDINATION_COOKIES_SCHEMA,
    COORDINATION_COOKIES_SEAL_SCHEMA,
    COORDINATION_COUNTERS_SCHEMA,
    COORDINATION_SYNC_SLOTS_SCHEMA,
    COORDINATION_THROTTLE_BUCKETS_SCHEMA,
    CRAWL_ARCHIVE_PAGES_SCHEMA,
    CRAWL_ARCHIVE_PAYLOADS_SCHEMA,
    CRAWL_ARCHIVES_SCHEMA,
    CRAWL_JOB_FRONTIER_SCHEMA,
    CRAWL_JOB_RESULTS_SCHEMA,
    CRAWL_JOB_VISITED_SCHEMA,
    CRAWL_JOBS_SCHEMA,
    CRAWL_SPILL_LEASES_SCHEMA,
    CRAWL_SPILLS_SCHEMA,
    CURRENT_SCHEMAS,
    INT64_EXCLUSIVE_BOUND,
    KEY_ADMIN_EVENTS_SCHEMA,
    LEGACY_COLUMNS,
    MIGRATION_IDS,
    MIGRATION_SEQUENCES,
    RESULT_CHUNKS_SCHEMA,
    RESULT_TOTALS_SCHEMA,
    RESULTS_SCHEMA,
    WATCH_DELIVERIES_SCHEMA,
    WATCHES_SCHEMA,
    WATCHES_SEAL_SCHEMA,
    ColumnSchema,
    IndexSchema,
    StoreSchema,
    TableSchema,
)

def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def create_table_sql(schema: TableSchema) -> str:
    key_columns = [column for column in schema.columns if column.primary_key_position]
    declarations: list[str] = []
    for column in schema.columns:
        declaration = f"  {_quote_identifier(column.name)} {column.sqlite_type}"
        # A composite key cannot be inline (SQLite rejects multiple column-level
        # PRIMARY KEYs) -- a table constraint instead; single keys stay inline.
        if column.primary_key_position and len(key_columns) == 1:
            declaration += " PRIMARY KEY"
        if column.not_null:
            declaration += " NOT NULL"
        if column.default is not None:
            declaration += f" DEFAULT {column.default}"
        declarations.append(declaration)
    body = ",\n".join(declarations)
    quoted_keys = ", ".join(_quote_identifier(column.name) for column in key_columns)
    if len(key_columns) > 1:
        return f"CREATE TABLE {_quote_identifier(schema.name)} (\n{body},\n  PRIMARY KEY ({quoted_keys})\n)"
    return f"CREATE TABLE {_quote_identifier(schema.name)} (\n{body}\n)"


def create_index_sql(schema: TableSchema, index: IndexSchema) -> str:
    """Render an index's DDL from its declaration -- a migration creates indexes
    through this renderer rather than spelling DDL itself, so the declared index
    and the one the drift check compares cannot be two different statements.
    """
    unique = "UNIQUE " if index.unique else ""
    name = _quote_identifier(index.name)
    table = _quote_identifier(schema.name)
    columns = ", ".join(_quote_identifier(column) for column in index.columns)
    where = f" WHERE {index.partial}" if index.partial else ""
    return f"CREATE {unique}INDEX {name} ON {table} ({columns}){where}"
