"""Read-door invariant: every bounded read under every import root in APP_ROOTS funnels through txn_read.

Receiver rule is conn, self.conn, or ... ._conn; aliased receivers no longer
escape; bare reads outside any door are offenders.
"""

from __future__ import annotations

import ast
import pathlib
import sqlite3
from collections.abc import Iterable

from crawlutron.storage.safe_db import read_txn_depth, txn_read
from tests import _walk_doors as _dw
from tests import _walk_primitives as _wp
from tests import _walk_readers as _wr
from tests import chokepoint_walks as _cw
from tests._walk_primitives import import_roots
from tests.chokepoint_paths import APP_ROOTS
from tests.chokepoint_walks import trees_under

_READ_DOOR_SURFACE_PATHS = tuple(path for root in APP_ROOTS for path, _ in trees_under(root))
from tests.rules import Registry, Rule

_READ_METHODS = frozenset({"execute", "executemany"})
_READ_KEYWORDS = frozenset({"select", "pragma", "with", "explain"})
_READ_DOOR = frozenset({"txn_read", "txn_write", "in_txn"})

#: sqlite_store.py: PRAGMAs on `conn` before any door can exist.
#: safe_db.py: `_exec` executes caller-supplied SQL; its callers own the door.
_SCOPE_EXCLUDE = frozenset({"sqlite_store.py", "safe_db.py"})
#: Import roots in import_roots() that APP_ROOTS does not walk yet; each row
#: carries a true reason and dies with it (#1697 widens APP_ROOTS when it lands).
OUTSIDE_APP_ROOTS: dict[str, str] = {
    "crawlutron_sdk": "consumer-facing client library, not an app surface the read door governs",
}


def package_names(roots: Iterable[str | pathlib.Path]) -> frozenset[str]:
    """The import package name of each root, given as paths or as
    ``packages/<member>/<name>`` import-root strings."""
    return frozenset(pathlib.PurePosixPath(str(root)).name for root in roots)


def _bare_read_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Bare storage reads outside the read door, file and line named. A call
    inside any read door is never an offender; outside a door, an undecidable
    operand is reported rather than skipped.
    """
    out: list[str] = []
    parents = _wp.parent_map(tree)
    for call, _callee in _wr.attribute_calls(tree):
        callee = _dw.conn_callee(call, _READ_METHODS)
        if callee is None:
            continue
        if _dw.inside_door(call, tree, parents, _READ_DOOR):
            continue
        owner = _wp.enclosing_function(call, parents)
        if owner is not None and owner.name == "configure_store_connection":
            continue
        sql = _dw.sql_operand(call, tree)
        if sql is None:
            out.append(
                _wp.offender_at(path, call, "bare read with an opaque SQL operand outside the read door")
            )
            continue
        if not (head := sql.lstrip().split()) or head[0].lower() not in _READ_KEYWORDS:
            continue
        out.append(_wp.offender_at(path, call, "bare read statement outside the read door"))
    return out


READ_DOOR_RULE = Rule(
    name="storage-reads-funnel-through-the-read-door",
    find=_bare_read_offenders,
    summary=(
        "executes a SELECT/PRAGMA/WITH/EXPLAIN outside txn_read/txn_write/in_txn; "
        "decidable SQL: literal, f-string literal prefix, module/function-constant name; "
        "an undecidable operand outside a door is reported, not skipped"
    ),
    scope=lambda *, exclude: (
        (path, tree)
        for root in APP_ROOTS
        for path, tree in _cw.trees_under(root)
        if "migrations" not in path.parts and path.name not in _SCOPE_EXCLUDE
    ),
    surface=_READ_DOOR_SURFACE_PATHS,
    bite=lambda: (
        'conn.execute("SELECT a FROM b")\n',
        'conn.execute("PRAGMA database_list")\n',
        'alias._conn.execute("SELECT a FROM b")\n',
        'SQL = "SELECT a FROM b"\nconn.execute(SQL)\n',
        'conn.execute(f"SELECT {col} FROM b")\n',
        'with txn_read(conn):\n    def helper():\n        conn.execute("SELECT a From b")\n',
        'def helper():\n    SQL = "SELECT a FROM b"\n    conn.execute(SQL)\n',
        "def helper(statement):\n    conn.execute(statement)\n",
    ),
    clean=lambda: (
        'with txn_read(conn):\n    conn.execute("SELECT count(*) FROM t")\n',
        'with txn_write(conn):\n    conn.execute("SELECT 1 FROM t")\n',
        'with in_txn(conn):\n    conn.execute("SELECT 1 FROM t")\n',
        'async with txn_read(conn):\n    conn.execute("SELECT a FROM b")\n',
        'with txn_read(conn):\n    SQL = "SELECT a FROM b"\n    conn.execute(SQL)\n',
        'def helper():\n    with txn_read(conn):\n        conn.execute("SELECT count(*) FROM t")\n',
        'conn.execute("INSERT INTO t (a, b) VALUES (1, 2)")\n',
        'conn.execute("BEGIN")\n',
        'something._rows.execute("SELECT a FROM b")\n',
    ),
)


RULES = Registry((READ_DOOR_RULE,))


def test_storage_reads_funnel_through_the_read_door() -> None:
    RULES.check_all_clean()


def test_read_door_rule_has_working_bite() -> None:
    RULES.check_all_bite()


def test_read_door_scope_matches_every_import_root() -> None:
    """The walked surface equals every import root: APP_ROOTS plus the named
    exclusions, so an import root outside both is a hole the assertion names."""
    assert set(package_names(APP_ROOTS)) | set(OUTSIDE_APP_ROOTS) == set(package_names(import_roots()))


def test_outside_app_root_rows_are_the_missing_roots() -> None:
    """The exclusion table is consulted: its rows name exactly the import roots
    APP_ROOTS does not walk, each with a non-empty reason."""
    missing = set(package_names(import_roots())) - set(package_names(APP_ROOTS))
    assert set(OUTSIDE_APP_ROOTS) == missing
    for name, reason in OUTSIDE_APP_ROOTS.items():
        assert name in missing, f"{name!r} is not a missing import root"
        assert reason.strip(), f"{name!r} carries no reason"


def test_outside_app_roots_cannot_be_an_empty_dead_table() -> None:
    """Drift guard: OUTSIDE_APP_ROOTS must not outlive its reason. When #1697
    lands and crawlutron_extract joins APP_ROOTS, delete its row -- and the
    constant once the table is empty -- so the table stays honest."""
    assert OUTSIDE_APP_ROOTS, "OUTSIDE_APP_ROOTS is empty but still declared"


# --------------------------------------------------------------------------- reentrancy


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v INTEGER)")
    conn.execute("INSERT INTO t VALUES (1, 10), (2, 20)")
    conn.commit()
    return conn


def test_txn_read_reentrant_joins_outer_snapshot() -> None:
    """Nested txn_read joins the outer snapshot: one BEGIN, same rows, depth restored."""
    conn = _connect()
    begin_count = 0

    def trace(sql: str) -> None:
        nonlocal begin_count
        if sql.strip().upper().startswith("BEGIN"):
            begin_count += 1

    conn.set_trace_callback(trace)
    depth_values: list[int] = []

    try:
        with txn_read(conn, owner="outer"):
            depth_values.append(read_txn_depth())
            outer_rows = conn.execute("SELECT * FROM t").fetchall()

            with txn_read(conn, owner="inner"):
                depth_values.append(read_txn_depth())
                inner_rows = conn.execute("SELECT * FROM t").fetchall()

            depth_values.append(read_txn_depth())
    finally:
        conn.set_trace_callback(None)
        conn.close()

    assert begin_count == 1, f"expected exactly one BEGIN, got {begin_count}"
    assert inner_rows == outer_rows, "inner and outer must see the same snapshot"
    assert depth_values == [1, 2, 1], f"depth should be 1->2->1, got {depth_values}"
    assert read_txn_depth() == 0, "depth restored to zero after outer exits"


def test_txn_read_reentrant_depth_restored_on_exception() -> None:
    """Depth is restored to zero even when the nested read raises."""
    conn = _connect()
    try:
        try:
            with txn_read(conn, owner="outer"):
                with txn_read(conn, owner="inner"):
                    raise ValueError("boom")
        except ValueError:
            pass
    finally:
        conn.close()
    assert read_txn_depth() == 0, "depth restored to zero after exception"


def test_txn_read_reentrant_cannot_escape_outer_snapshot() -> None:
    """A nested read cannot open its own snapshot: no second BEGIN, same rows."""
    conn = _connect()
    begin_sqls: list[str] = []

    def trace(sql: str) -> None:
        if sql.strip().upper().startswith("BEGIN"):
            begin_sqls.append(sql)

    conn.set_trace_callback(trace)
    try:
        with txn_read(conn, owner="outer"):
            before = conn.execute("SELECT * FROM t").fetchall()
            with txn_read(conn, owner="inner"):
                after = conn.execute("SELECT * FROM t").fetchall()
            assert len(begin_sqls) == 1, f"expected exactly one BEGIN, got {len(begin_sqls)}"
            assert before == after, "inner must see the outer snapshot"
    finally:
        conn.set_trace_callback(None)
        conn.close()
