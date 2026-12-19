"""AST-walked predicate ledger mapping guard-helper branches to named plant rows."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass

import pytest

_PREDICATE_CALLS = frozenset({"isinstance", "any"})


@dataclass(frozen=True)
class _PredicateSite:
    """One predicate expression in a guard helper, keyed by function and occurrence."""

    function: str
    expression: str
    occurrence: int


@dataclass(frozen=True)
class _GuardPredicate:
    """A guard-helper predicate mapped to the named plant rows that kill it."""

    function: str
    expression: str
    rows: tuple[str, ...]
    occurrence: int = 0


def _plant_params(rows: Iterable[tuple[str, object, object]]) -> list[object]:
    """Named pytest parameter sets from (row, source, expected) plant tables."""
    return [pytest.param(source, expected, id=row) for row, source, expected in rows]


def _predicate_exprs(function: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[ast.expr, ...]:
    """Every decision, comparison, boolop, negation and isinstance/any call in a function."""
    selected: dict[int, ast.expr] = {}

    def add(expr: ast.expr) -> None:
        selected[id(expr)] = expr

    for node in ast.walk(function):
        if isinstance(node, (ast.If, ast.IfExp, ast.While)):
            add(node.test)
        elif isinstance(node, ast.comprehension):
            for condition in node.ifs:
                add(condition)
        if isinstance(node, (ast.BoolOp, ast.Compare)):
            add(node)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            add(node)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _PREDICATE_CALLS:
                add(node)
    return tuple(
        sorted(
            selected.values(),
            key=lambda expr: (getattr(expr, "lineno", 0), getattr(expr, "col_offset", 0)),
        )
    )


def _predicate_sites(source: str, functions: tuple[str, ...]) -> tuple[_PredicateSite, ...]:
    """Every predicate site in the named top-level helper functions, in source order."""
    tree = ast.parse(source)
    wanted = frozenset(functions)
    found = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted
    }
    if frozenset(found) != wanted:
        raise AssertionError(f"missing helper functions: {sorted(wanted - frozenset(found))}")
    sites: list[_PredicateSite] = []
    for name in functions:
        counts: dict[str, int] = {}
        for expr in _predicate_exprs(found[name]):
            expression = ast.unparse(expr)
            occurrence = counts.get(expression, 0)
            counts[expression] = occurrence + 1
            sites.append(_PredicateSite(name, expression, occurrence))
    return tuple(sites)


def _assert_predicate_ledger(
    source: str,
    functions: tuple[str, ...],
    ledger: Iterable[_GuardPredicate],
    row_names: frozenset[str],
) -> None:
    """Require exact predicate coverage and every mapped row to name a live plant row."""
    entries = tuple(ledger)
    keys = [(entry.function, entry.expression, entry.occurrence) for entry in entries]
    if len(set(keys)) != len(keys):
        raise AssertionError("duplicate predicate ledger entries")
    site_keys = [
        (site.function, site.expression, site.occurrence) for site in _predicate_sites(source, functions)
    ]
    if set(site_keys) != set(keys):
        missing = sorted(set(site_keys) - set(keys))
        stale = sorted(set(keys) - set(site_keys))
        raise AssertionError(f"predicate ledger drift; missing={missing}; stale={stale}")
    unknown: list[tuple[str, str]] = []
    for entry in entries:
        if not entry.rows:
            raise AssertionError(f"predicate {entry.function}:{entry.expression} maps no killing row")
        unknown.extend((entry.expression, row) for row in entry.rows if row not in row_names)
    if unknown:
        raise AssertionError(f"predicate ledger names unknown rows: {sorted(set(unknown))}")
