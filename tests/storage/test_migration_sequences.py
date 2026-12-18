"""Every migration belongs to exactly one schema sequence and upgrades from 0010."""

from __future__ import annotations

import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import replace

from crawlutron.storage.migrations import (
    COMPANION_SCHEMAS,
    CURRENT_SCHEMAS,
    MIGRATION_SEQUENCES,
    StoreSchema,
    create_index_sql,
    create_table_sql,
    migrate_store,
    schema_drift,
    stamp_store,
)
from scripts.walk_primitives import files_on_disk
from tests.chokepoint_paths import REPO_ROOT

MIGRATIONS_ROOT = REPO_ROOT / "packages" / "core" / "src" / "crawlutron" / "storage" / "migrations"


def test_every_on_disk_migration_belongs_to_exactly_one_schema_sequence():
    on_disk = {path.stem for path in files_on_disk(MIGRATIONS_ROOT, "0*.py")}
    counts = Counter(name for sequence in MIGRATION_SEQUENCES.values() for name in sequence)
    duplicated = sorted(name for name, count in counts.items() if count > 1)
    assert duplicated == [], f"migrations claimed by more than one schema sequence: {duplicated}"
    assert set(counts) == on_disk, (
        f"migrations missing from schema sequences: {sorted(on_disk - set(counts))}; "
        f"sequence ids with no file: {sorted(set(counts) - on_disk)}"
    )


def test_a_store_stamped_through_0010_upgrades_to_the_policy_manifest_column(tmp_path, monkeypatch):
    db_path = tmp_path / "stamped-0010.db"
    current = CURRENT_SCHEMAS[StoreSchema.CRAWL_JOBS]
    legacy = replace(current, columns=tuple(c for c in current.columns if c.name != "policy_manifest"))
    with closing(sqlite3.connect(db_path)) as conn:
        for table in (legacy, *COMPANION_SCHEMAS[StoreSchema.CRAWL_JOBS]):
            conn.execute(create_table_sql(table))
            for index in table.indexes:
                conn.execute(create_index_sql(table, index))
        conn.commit()

    sequence = MIGRATION_SEQUENCES[StoreSchema.CRAWL_JOBS]
    through = sequence[: sequence.index("0010_crawl_jobs_add_frontier_priority") + 1]
    with monkeypatch.context() as scoped:
        scoped.setitem(MIGRATION_SEQUENCES, StoreSchema.CRAWL_JOBS, through)
        scoped.setitem(CURRENT_SCHEMAS, StoreSchema.CRAWL_JOBS, legacy)
        marked = stamp_store(db_path, StoreSchema.CRAWL_JOBS)
        assert marked == "0010_crawl_jobs_add_frontier_priority"
        with closing(sqlite3.connect(db_path)) as conn:
            stamped = {row[0] for row in conn.execute("SELECT migration_id FROM _yoyo_migration")}
        assert "0010_crawl_jobs_add_frontier_priority" in stamped
        assert "0011_crawl_jobs_add_policy_manifest" not in stamped

    migrate_store(db_path, StoreSchema.CRAWL_JOBS)

    with closing(sqlite3.connect(db_path)) as after:
        columns = tuple(str(row[1]) for row in after.execute("PRAGMA table_info(crawl_jobs)"))
        assert "policy_manifest" in columns
        assert schema_drift(after, CURRENT_SCHEMAS[StoreSchema.CRAWL_JOBS], StoreSchema.CRAWL_JOBS) == ()
        applied = {row[0] for row in after.execute("SELECT migration_id FROM _yoyo_migration")}
    assert applied - stamped == {"0011_crawl_jobs_add_policy_manifest"}
