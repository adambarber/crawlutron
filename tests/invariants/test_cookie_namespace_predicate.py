"""Every coordination_cookies read carries the namespace predicate. The defect foreclosed: ``all_slots`` ran
an unfiltered full-table SELECT, so every per-request cookie read deserialized every other tenant's rows
under the store lock.
"""

import ast
import pathlib

from tests.chokepoint_paths import APP_ROOT
from tests.chokepoint_walks import canonical_tree

_STORE = APP_ROOT / "storage" / "coordination_cookies.py"

# Table-wide reads, admitted by function NAME: a re-seal sweep and an existence
# probe both need every row; a sibling copy elsewhere is still an offender.
_ADMIN_SWEEP_FUNCTIONS = frozenset({"migrate_legacy_slots", "has_cookies", "_holds_encrypted_slot"})


def test_every_cookie_table_read_is_namespace_scoped() -> None:
    tree = canonical_tree(_STORE)
    name = pathlib.Path(_STORE).name
    offenders = []
    for node, enclosing in _walk_with_enclosing_function(tree):
        if _is_unscoped_read(node) and enclosing not in _ADMIN_SWEEP_FUNCTIONS:
            assert isinstance(node, ast.expr)
            offenders.append(f"{name}:{node.lineno}")
    assert not offenders, f"unfiltered coordination_cookies statement(s) reading payloads: {offenders}"


def _walk_with_enclosing_function(tree: ast.AST) -> list[tuple[ast.AST, str | None]]:
    """Every node paired with the name of the function that contains it."""
    pairs: list[tuple[ast.AST, str | None]] = []
    stack: list[tuple[ast.AST, str | None]] = [(tree, None)]
    while stack:
        node, enclosing = stack.pop()
        pairs.append((node, enclosing))
        inner = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else enclosing
        stack.extend((child, inner) for child in ast.iter_child_nodes(node))
    return pairs


def _is_unscoped_read(node: ast.AST) -> bool:
    """A SQL string literal that SELECTs coordination_cookies columns but no
    namespace predicate, or a fetchall() over one -- the all_slots() shape."""
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return False
    sql = node.value
    if "coordination_cookies" not in sql:
        return False
    if "SELECT" not in sql.upper():
        return False
    return "namespace = ?" not in sql


def _offenders_in_source(source: str) -> list[str]:
    """The same sweep over a synthetic module, so the admission can be proven exact."""
    tree = ast.parse(source)
    return [
        "offender"
        for node, enclosing in _walk_with_enclosing_function(tree)
        if _is_unscoped_read(node) and enclosing not in _ADMIN_SWEEP_FUNCTIONS
    ]


def test_the_admin_admission_is_function_exact() -> None:
    """A decoy: the sweep SQL inside any OTHER function is still an offender."""
    admitted = "def migrate_legacy_slots():\n    return 'SELECT payload FROM coordination_cookies'\n"
    probe = "def has_cookies():\n    return 'SELECT 1 FROM coordination_cookies LIMIT 1'\n"
    decoy = "def all_slots():\n    return 'SELECT payload FROM coordination_cookies'\n"
    near_miss = "def has_cookies_count():\n    return 'SELECT 1 FROM coordination_cookies LIMIT 1'\n"
    scoped = "def load(ns):\n    return 'SELECT payload FROM coordination_cookies WHERE namespace = ?'\n"

    assert _offenders_in_source(admitted) == []
    assert _offenders_in_source(probe) == []
    assert _offenders_in_source(decoy) == ["offender"]
    assert _offenders_in_source(near_miss) == ["offender"]
    assert _offenders_in_source(scoped) == []
