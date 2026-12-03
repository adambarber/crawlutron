"""Write-door invariant: every storage write funnels through txn_write/in_txn.

Decidable SQL: literal, f-string literal prefix, module-constant name; an undecidable
operand outside a door is reported, not skipped.
"""

from __future__ import annotations

import ast
import pathlib

from tests._walk_doors import conn_callee, inside_door, sql_operand
from tests._walk_primitives import enclosing_function, offender_at, parent_map
from tests._walk_readers import attribute_calls
from tests.chokepoint_paths import APP_ROOTS
from tests.chokepoint_walks import trees_under
from tests.rules import Registry, Rule

_WRITE_DOOR_SURFACE_PATHS = tuple(path for root in APP_ROOTS for path, _ in trees_under(root))

#: sqlite_store.py PRAGMAs precede any door; safe_db.py `_exec` runs caller SQL.
#: Named exclusions with written reasons, never a widened skip.
_SCOPE_EXCLUDE = frozenset({"sqlite_store.py", "safe_db.py"})

_WRITE_METHODS = frozenset({"execute", "executemany", "commit", "rollback", "executescript"})
_WRITE_KEYWORDS = frozenset({"insert", "update", "delete", "begin"})
_WRITE_DOOR = frozenset({"txn_write", "in_txn"})
_READ_DOOR = frozenset({"txn_read"})


def _inside_configure_store_connection(call: ast.Call, parents: dict[int, ast.AST]) -> bool:
    owner = enclosing_function(call, parents)
    return owner is not None and owner.name == "configure_store_connection"


def _bare_write_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Bare storage writes outside the write door, file and line named.

    The write door is skipped first; an opaque operand inside txn_read reads
    as a read and is not reported -- the read door owns that surface.
    """
    out: list[str] = []
    parents = parent_map(tree)
    for call, _callee in attribute_calls(tree):
        func = conn_callee(call, _WRITE_METHODS)
        if func is None:
            continue
        if inside_door(call, tree, parents, _WRITE_DOOR):
            continue
        if _inside_configure_store_connection(call, parents):
            continue
        if func.attr in {"commit", "rollback", "executescript"}:
            out.append(offender_at(path, call, f"direct {func.attr}() outside the write door"))
            continue
        sql = sql_operand(call, tree)
        if sql is None:
            if inside_door(call, tree, parents, _READ_DOOR):
                continue  # opaque operand inside txn_read: ungoverned here, the read door owns it
            out.append(
                offender_at(path, call, "bare write with an opaque SQL operand outside the write door")
            )
            continue
        head = sql.lstrip().split()
        if not head or head[0].lower() not in _WRITE_KEYWORDS:
            continue
        out.append(offender_at(path, call, "bare write statement outside the write door"))
    return out


WRITE_DOOR_RULE = Rule(
    name="storage-writes-funnel-through-the-write-door",
    find=_bare_write_offenders,
    summary=(
        "executes an INSERT/UPDATE/DELETE/BEGIN, or a direct commit/rollback/"
        "executescript, outside txn_write/in_txn; "
        "decidable SQL: literal, f-string literal prefix, module-constant name; "
        "an undecidable operand outside any door is reported, not skipped; "
        "an undecidable operand inside txn_read is indistinguishable from a read "
        "and is not reported (the read door owns that surface); "
        "txn_read is a read door and admits no write accounting"
    ),
    scope=lambda *, exclude: (
        (path, tree)
        for root in APP_ROOTS
        for path, tree in trees_under(root)
        if "migrations" not in path.parts and path.name not in _SCOPE_EXCLUDE
    ),
    surface=_WRITE_DOOR_SURFACE_PATHS,
    bite=lambda: (
        'conn.execute("UPDATE t SET x = 1")\n',
        'alias._conn.execute("UPDATE t SET x = 1")\n',
        'SQL = "UPDATE t SET x = 1"\nconn.execute(SQL)\n',
        'store._conn.execute("BEGIN")\n',
        'conn.execute(f"UPDATE t SET {col} = 1")\n',
        "conn.execute(stmt)\n",
        'with txn_read(conn):\n    conn.execute("UPDATE t SET x = 1")\n',
        'with txn_write(conn):\n    def helper():\n        conn.execute("UPDATE t SET x = 1")\n',
    ),
    clean=lambda: (
        'with txn_write(conn):\n    conn.execute("UPDATE t SET x = 1")\n',
        'with in_txn(conn):\n    conn.execute("UPDATE t SET x = 1")\n',
        'def configure_store_connection(conn):\n    conn.execute("PRAGMA busy_timeout=5000")\n',
        'def helper():\n    with txn_write(conn):\n        conn.execute("UPDATE t SET x = 1")\n',
        'conn.execute("SELECT * FROM t")\n',
        'self._conn.execute("PRAGMA busy_timeout=5000")\n',
        'something._rows.execute("UPDATE t SET x = 1")\n',
        'conn.execute(f"SELECT * FROM {table}")\n',
        "with txn_write(conn):\n    conn.execute(stmt)\n",
        "with txn_read(conn):\n    conn.execute(stmt)\n",
        "def configure_store_connection(conn):\n    conn.execute(stmt)\n",
    ),
)


RULES = Registry((WRITE_DOOR_RULE,))


def test_storage_writes_funnel_through_the_write_door() -> None:
    RULES.check_all_clean()


def test_write_door_rule_has_working_bite() -> None:
    RULES.check_all_bite()
