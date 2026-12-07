"""A literal cap must be inventoried, and the frozen ledger may only shrink.

A cap with no derivation and no operator knob is either a safety bound with a
written reason or a defect; the ledger makes the choice explicit, so it cannot drift.
"""

from __future__ import annotations

import ast
import pathlib
import re
import sys

import pytest

from crawlutron.runtime.cap_inventory import CAPS, LITERAL_CAP_RATCHET
from crawlutron.runtime.cap_inventory_model import CONFIGURED, DERIVED, FIELD_DEFAULT, SAFETY
from tests._walk_primitives import canonical_tree, discovered_files
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import trees_under
from tests.rules import Bites, Registry, Rule
from utils.paths import member_src_roots

_PRODUCTION_SURFACE_PATHS = tuple(path for root in member_src_roots() for path, _ in trees_under(root))

#: A cap-shaped name: a MAX/MIN prefix or one of the ceiling/floor suffix families.
_CAP_NAME = re.compile(
    r"(^_?(MAX|MIN)_)"
    r"|(_(CAP|CEILING|LIMIT|FLOOR|DEPTH|SIZE|WORKERS|WORKER|CONCURRENCY|ENTRIES|RETRIES"
    r"|ATTEMPTS|TTL|QUOTA|CONNECTIONS|PAGES|RENDERS|SLOTS|BUDGET|BYTES|COUNT))$",
    re.IGNORECASE,
)


def _literal(node: ast.expr | None) -> int | float | None:
    """The numeric value of a constant expression (literals, +, *, <<), or None."""
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        operand = _literal(node.operand)
        return -operand if operand is not None else None
    if isinstance(node, ast.BinOp):
        return _arithmetic(node)
    return None


def _arithmetic(node: ast.BinOp) -> int | float | None:
    """Fold a constant Add/Mult/LShift; a non-constant or unsupported form is None."""
    left, right = _literal(node.left), _literal(node.right)
    if left is None or right is None:
        return None
    if isinstance(node.op, ast.Add):
        return left + right
    if isinstance(node.op, ast.Mult):
        return left * right
    if isinstance(node.op, ast.LShift) and isinstance(left, int) and isinstance(right, int):
        if 0 <= right <= 64:
            return left << right
    if isinstance(node.op, ast.Pow) and isinstance(left, int) and isinstance(right, int):
        if 0 <= right <= 64:
            return left**right
    return None


def _name_targets(target: ast.expr, value: ast.expr | None) -> list[tuple[ast.Name, ast.expr | None]]:
    """Name targets with their values; a tuple unpack pairs element-wise."""
    if isinstance(target, ast.Name):
        return [(target, value)]
    if (
        isinstance(target, (ast.Tuple, ast.List))
        and isinstance(value, (ast.Tuple, ast.List))
        and len(target.elts) == len(value.elts)
    ):
        return [
            pair
            for element, item in zip(target.elts, value.elts, strict=True)
            for pair in _name_targets(element, item)
        ]
    return []


def _caps_in_body(body: list[ast.stmt]) -> list[tuple[str, int, int | float]]:
    """Caps bound in one statement body; a class body recurses, a function does not."""
    found: list[tuple[str, int, int | float]] = []
    for node in body:
        if isinstance(node, ast.ClassDef):
            found.extend(_caps_in_body(node.body))
            continue
        if isinstance(node, ast.Assign):
            targets: list[ast.expr] = list(node.targets)
            raw: ast.expr | None = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            raw = node.value
        else:
            continue
        for target in targets:
            for name, assigned in _name_targets(target, raw):
                value = _literal(assigned)
                if value is not None and _CAP_NAME.search(name.id):
                    found.append((name.id, name.lineno, value))
    return found


def _caps_in_tree(tree: ast.Module) -> list[tuple[str, int, int | float]]:
    """Every numeric cap in a module and its class bodies; function locals are out of scope.

    Admitted: name or tuple targets whose value folds from numeric constants
    (+, *, <<, **, unary -); call defaults and attribute targets are not caps.
    """
    return _caps_in_body(tree.body)


def _caps_in(path: pathlib.Path) -> list[tuple[str, int, int | float]]:
    """The caps in a file, read through the one sanctioned parse door."""
    return _caps_in_tree(canonical_tree(path))


def _relative(path: pathlib.Path) -> str:
    """The repo-relative path, or the bare name for a synthetic proof path."""
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _production_trees(
    *, exclude: frozenset[str] = frozenset()
) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """Every module in every workspace member's src, minus the rule's exempt names."""
    return tuple(
        (path, tree)
        for root in member_src_roots()
        for path, tree in trees_under(root)
        if path.name not in exclude
    )


_KNOWN = {(row.module, row.name) for row in CAPS}


def _unregistered_in_tree(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Caps in this module with no inventory row, each naming its line and value."""
    module = _relative(path)
    return [
        f"{module}:{line} {name} = {value}"
        for name, line, value in _caps_in_tree(tree)
        if (module, name) not in _KNOWN
    ]


_CAP_RULE = Rule(
    name="every-literal-cap-is-derived-configured-or-a-safety-bound",
    find=_unregistered_in_tree,
    bite=lambda: Bites("MAX_QUEUE_DEPTH = 64\n", marker="MAX_QUEUE_DEPTH"),
    clean=lambda: ("SENTINEL = 0\n", "MAX_THINGS = get_env_int('X', 1)\n"),
    summary="derive the cap from resources, make it a documented knob, or justify it in cap_inventory",
    scope=_production_trees,
    surface=_PRODUCTION_SURFACE_PATHS,
)


def live_caps() -> dict[tuple[str, str], tuple[int, int | float]]:
    """Every literal cap in production source, keyed by (module, name)."""
    found: dict[tuple[str, str], tuple[int, int | float]] = {}
    for path, tree in _production_trees():
        module = _relative(path)
        for name, line, value in _caps_in_tree(tree):
            key = (module, name)
            assert key not in found, f"two caps share {module}:{name}; the ledger would collapse them"
            found[key] = (line, value)
    assert found, "the walk resolved no literal caps; it would silently guard nothing"
    return found


def unregistered_caps(
    live: dict[tuple[str, str], tuple[int, int | float]],
) -> list[str]:
    """The live caps with no inventory row, as ``module:line name = value``."""
    return [
        f"{module}:{line} {name} = {value}"
        for (module, name), (line, value) in sorted(live.items())
        if (module, name) not in _KNOWN
    ]


def test_every_literal_cap_is_inventoried() -> None:
    """A new un-derived, un-configurable cap reds here, named with its line."""
    Registry((_CAP_RULE,)).check_all_clean()


def test_a_planted_cap_is_named_with_its_line() -> None:
    """The detector must report a planted cap rather than pass over the tree."""
    offenders = _unregistered_in_tree(ast.parse("MAX_QUEUE_DEPTH = 999\n"), pathlib.Path("planted.py"))
    assert offenders == ["planted.py:1 MAX_QUEUE_DEPTH = 999"]


def test_a_planted_non_cap_is_left_alone() -> None:
    """The detector reads cap-shaped names only, so ordinary constants stay out."""
    tree = ast.parse("SENTINEL = 0\nEPSILON = 0.01\nLABEL = 'x'\n")
    assert _caps_in_tree(tree) == []


def test_the_inventory_has_no_stale_rows() -> None:
    """A row whose literal moved or was derived must be deleted, not left behind."""
    live = live_caps()
    stale = [f"{row.module}: {row.name}" for row in CAPS if (row.module, row.name) not in live]
    assert not stale, "inventory rows with no literal left in the tree:\n" + "\n".join(stale)


def test_the_literal_cap_ledger_only_shrinks() -> None:
    """Counts move down only: deriving a cap lowers this number, nothing raises it."""
    count = len(live_caps())
    assert count <= LITERAL_CAP_RATCHET, (
        f"{count} literal caps exceeds the frozen ledger of {LITERAL_CAP_RATCHET}; "
        "derive the cap from resources or delete a safety bound instead of raising it"
    )


def test_every_inventory_row_states_a_decision() -> None:
    """A row is a reason, not a label: an unknown class or a stub rationale is a defect."""
    allowed = {DERIVED, CONFIGURED, SAFETY, FIELD_DEFAULT}
    for row in CAPS:
        assert row.klass in allowed, f"{row.module}:{row.name} has unknown class {row.klass!r}"
        assert len(row.rationale.split()) >= 5, f"{row.module}:{row.name} has no written reason"


def test_configured_caps_name_a_documented_knob() -> None:
    """A 'configured' row must point at a knob that is documented and actually read."""
    documented = discovered_files(REPO_ROOT, ".env.example", include_content=True)[REPO_ROOT / ".env.example"]
    trees = {_relative(path): tree for path, tree in _production_trees()}
    for row in CAPS:
        if row.klass != CONFIGURED:
            continue
        assert row.knob, f"{row.module}:{row.name} is configured but names no knob"
        assert row.knob in documented, f"{row.knob} is not documented in .env.example"
        assert row.module in trees, f"{row.module} is not a production module"
        assert row.knob in ast.unparse(trees[row.module]), f"{row.knob} is documented but no module reads it"


def test_constant_arithmetic_is_a_literal_cap() -> None:
    """Mutant killed: a detector that only sees a single-token literal."""
    tree = ast.parse("MAX_BYTES = 16 * 1024 * 1024\nMIN_SLOTS = 1 << 4\nMAX_MIXED = (2 + 1) * 8\n")
    assert [(name, value) for name, _line, value in _caps_in_tree(tree)] == [
        ("MAX_BYTES", 16777216),
        ("MIN_SLOTS", 16),
        ("MAX_MIXED", 24),
    ]


def test_a_planted_arithmetic_cap_is_named_with_its_line() -> None:
    """The detector must report a planted arithmetic cap, not pass over it."""
    offenders = _unregistered_in_tree(ast.parse("\nMAX_QUEUE_DEPTH = 32 * 2\n"), pathlib.Path("planted.py"))
    assert offenders == ["planted.py:2 MAX_QUEUE_DEPTH = 64"]


def test_a_non_constant_arithmetic_cap_is_not_a_literal() -> None:
    """A cap computed from a call is not a literal: it must be derived, not inventoried."""
    tree = ast.parse("MAX_THINGS = get_env_int('X', 1) * 2\n")
    assert _caps_in_tree(tree) == []


def test_tuple_unpack_targets_are_paired_with_their_values() -> None:
    """Mutant killed: dropping a cap-shaped name bound by tuple unpacking."""
    tree = ast.parse("MAX_A, other = 5, 1\n")
    assert [(name, value) for name, _line, value in _caps_in_tree(tree)] == [("MAX_A", 5)]


def test_a_class_level_cap_is_a_literal_cap() -> None:
    """Mutant killed: walking only module-level statements."""
    tree = ast.parse("class Limits:\n    MAX_ROWS = 10\n")
    assert [(name, value) for name, _line, value in _caps_in_tree(tree)] == [("MAX_ROWS", 10)]


def test_a_nested_class_cap_is_walked_too() -> None:
    """A class inside a class is still a class body: the walk recurses."""
    tree = ast.parse("class Outer:\n    class Inner:\n        MIN_SLOTS = 3\n")
    assert [(name, value) for name, _line, value in _caps_in_tree(tree)] == [("MIN_SLOTS", 3)]


def test_a_function_local_cap_is_out_of_scope() -> None:
    """The walk's pinned scope: module statements and class bodies, never function locals."""
    tree = ast.parse("def f():\n    MAX_LOCAL = 5\n    return MAX_LOCAL\n")
    assert _caps_in_tree(tree) == []


def test_power_arithmetic_is_a_literal_cap() -> None:
    """Mutant killed: 2 ** 20 read as an opaque expression."""
    tree = ast.parse("MAX_BYTES = 2 ** 20\n")
    assert [(name, value) for name, _line, value in _caps_in_tree(tree)] == [("MAX_BYTES", 1048576)]


def test_a_call_valued_default_is_not_a_literal_cap() -> None:
    """The documented scope: field(default=...) is a model default, not a literal."""
    tree = ast.parse("class M:\n    MAX_X = field(default=5)\n")
    assert _caps_in_tree(tree) == []


def test_a_cap_inside_a_conditional_is_out_of_scope() -> None:
    """The documented scope: only direct module/class statements are admitted."""
    tree = ast.parse("if True:\n    MAX_X = 5\n")
    assert _caps_in_tree(tree) == []


def test_two_caps_with_one_name_in_one_module_do_not_collapse(monkeypatch) -> None:
    """Mutant killed: a ledger dict keyed by (module, name) keeping only the last."""
    tree = ast.parse("MAX_A = 1\nMAX_A = 2\n")
    monkeypatch.setattr(sys.modules[__name__], "_production_trees", lambda: ((pathlib.Path("x.py"), tree),))
    with pytest.raises(AssertionError, match="MAX_A"):
        live_caps()
