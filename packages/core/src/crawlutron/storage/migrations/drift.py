"""Live-table schema drift: how a database differs from the declared manifest."""

from __future__ import annotations

import sqlite3
from typing import cast

from crawlutron.storage.sqlite_store import table_columns, table_indexes

from .manifest import (
    COMPANION_SCHEMAS,
    LEGACY_COLUMNS,
    ColumnSchema,
    IndexSchema,
    StoreSchema,
    TableSchema,
)

__all__ = ["legacy_stamp_drift", "schema_drift"]


def _actual_columns(conn: sqlite3.Connection, table_name: str) -> tuple[ColumnSchema, ...]:
    return tuple(
        ColumnSchema(
            name=column.name,
            sqlite_type=column.sqlite_type,
            not_null=bool(column.not_null),
            default=cast("str | None", column.default),
            primary_key_position=column.primary_key_position,
        )
        for column in table_columns(conn, table_name)
    )


def _actual_indexes(conn: sqlite3.Connection, table_name: str) -> tuple[IndexSchema, ...]:
    return tuple(
        sorted(
            (
                IndexSchema(
                    name=index.name,
                    columns=index.columns,
                    unique=bool(index.unique),
                    partial=index.where,
                )
                for index in table_indexes(conn, table_name)
                if index.origin != "pk"
            ),
            key=lambda index: index.name,
        )
    )


def _index_drift(conn: sqlite3.Connection, schema: TableSchema) -> tuple[str, ...]:
    actual = _actual_indexes(conn, schema.name)
    expected = tuple(sorted(schema.indexes, key=lambda index: index.name))
    if actual == expected:
        return ()
    return (f"indexes: expected={expected!r} actual={actual!r}",)


def _column_drift(
    conn: sqlite3.Connection,
    schema: TableSchema,
    *,
    allowed: dict[str, ColumnSchema],
    check_indexes: bool = True,
) -> tuple[str, ...]:
    """Compare a live table against the declared manifest BY COLUMN NAME.

    SQLite appends ALTER TABLE columns to the end, so order is not a contract --
    positional comparison would reject every database this service has built.
    """
    actual = {column.name: column for column in _actual_columns(conn, schema.name)}
    expected = {column.name: column for column in schema.columns}
    drift: list[str] = []
    for name in sorted(expected.keys() - actual.keys()):
        drift.append(f"missing column: {name}")
    for name in sorted(actual.keys() - expected.keys() - allowed.keys()):
        drift.append(f"unknown column: {name}")
    for name in sorted(actual.keys() & expected.keys()):
        if actual[name] != expected[name]:
            drift.append(f"column {name}: expected={expected[name]!r} actual={actual[name]!r}")
    for name in sorted(actual.keys() & allowed.keys()):
        if actual[name] != allowed[name]:
            drift.append(f"legacy column {name}: expected={allowed[name]!r} actual={actual[name]!r}")
    if check_indexes:
        drift.extend(_index_drift(conn, schema))
    return tuple(drift)


def schema_drift(
    conn: sqlite3.Connection, schema: TableSchema, store_schema: StoreSchema | None = None
) -> tuple[str, ...]:
    """How a live table differs from the declaration, plus its companions' drift.
    Pass ``store_schema`` to hold the tables a store owns beyond its own to their
    declared shape too -- so a store cannot be half-migrated; omit for one table.
    """
    drift = _column_drift(conn, schema, allowed={})
    if store_schema is not None:
        drift += _companion_drift(conn, store_schema)
    return drift


def _companion_drift(conn: sqlite3.Connection, store_schema: StoreSchema) -> tuple[str, ...]:
    """Check the tables a store schema owns beyond its primary table.

    An absent companion is drift too: its creating migration cannot be marked
    applied without the tables present."""
    drift: list[str] = []
    for companion in COMPANION_SCHEMAS.get(store_schema, ()):
        if not _table_named(conn, companion.name):
            drift.append(f"companion {companion.name}: missing table")
            continue
        drift.extend(
            f"companion {companion.name}: {item}" for item in _column_drift(conn, companion, allowed={})
        )
    return tuple(drift)


def _table_named(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table_name,)
    ).fetchone()
    return row is not None


def legacy_stamp_drift(
    conn: sqlite3.Connection,
    schema: TableSchema,
    store_schema: StoreSchema,
) -> tuple[str, ...]:
    # Indexes are created by migrations applied after the stamp, so a stamped
    # legacy table must not be required to carry them yet.
    return _column_drift(
        conn,
        schema,
        allowed={column.name: column for column in LEGACY_COLUMNS[store_schema]},
        check_indexes=False,
    )
