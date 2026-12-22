"""A literal cap must be inventoried, and the frozen ledger may only shrink.

A cap with no derivation and no operator knob is either a safety bound with a
written reason or a defect; the ledger makes the choice explicit, so it cannot drift.
"""

from __future__ import annotations

import ast
import pathlib
import re

from crawlutron.runtime.cap_inventory import CAPS, LITERAL_CAP_RATCHET
from crawlutron.runtime.cap_inventory_model import CONFIGURED, DERIVED, SAFETY
from tests._walk_primitives import canonical_tree, discovered_files
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import tree_paths_under, trees_under
from tests.rules import Bites, Registry, Rule
from utils.paths import member_src_roots

_PRODUCTION_SURFACE_PATHS = tuple(path for root in member_src_roots() for path in tree_paths_under(root))

#: A cap-shaped name: a MAX/MIN prefix or one of the ceiling/floor suffix families.
_CAP_NAME = re.compile(
    r"(^_?(MAX|MIN)_)"
    r"|(_(CAP|CEILING|LIMIT|FLOOR|DEPTH|SIZE|WORKERS|WORKER|CONCURRENCY|ENTRIES|RETRIES"
    r"|ATTEMPTS|TTL|QUOTA|CONNECTIONS|PAGES|RENDERS|SLOTS|BUDGET|BYTES|COUNT))$",
    re.IGNORECASE,
)


def _literal(node: ast.expr | None) -> int | float | None:
    """The numeric value of a module-level literal assignment, or None."""
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
    ):
        operand = node.operand.value
        if isinstance(operand, (int, float)) and not isinstance(operand, bool):
            return -operand
    return None


def _caps_in_tree(tree: ast.Module) -> list[tuple[str, int, int | float]]:
    """Every ``NAME = <number>`` in one module whose name reads as a cap."""
    found: list[tuple[str, int, int | float]] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets: list[ast.expr] = list(node.targets)
            raw: ast.expr | None = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            raw = node.value
        else:
            continue
        value = _literal(raw)
        if value is None:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and _CAP_NAME.search(target.id):
                found.append((target.id, target.lineno, value))
    return found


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


def _production_paths(*, exclude: frozenset[str] = frozenset()) -> tuple[pathlib.Path, ...]:
    """Every module path in every workspace member's src, minus the rule's exempt names; path-only."""
    skip = frozenset(exclude)
    return tuple(
        path for root in member_src_roots() for path in tree_paths_under(root) if path.name not in skip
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
    scope=_production_paths,
    surface=_PRODUCTION_SURFACE_PATHS,
)


def live_caps() -> dict[tuple[str, str], tuple[int, int | float]]:
    """Every literal cap in production source, keyed by (module, name)."""
    found: dict[tuple[str, str], tuple[int, int | float]] = {}
    for path, tree in _production_trees():
        module = _relative(path)
        for name, line, value in _caps_in_tree(tree):
            found[(module, name)] = (line, value)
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


test_cap_rule_clean, test_cap_rule_bite = Registry((_CAP_RULE,)).as_tests()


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
    allowed = {DERIVED, CONFIGURED, SAFETY}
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
