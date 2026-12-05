"""Metrics ratchets: the RuboCop Metrics family, for a project Ruff does not cover.

Ruff owns the complexity half; the four measures below are BUDGETS, and
``largest class`` measures the worst class, not a count."""

from __future__ import annotations

import ast
import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from scripts.ast_scopes import is_scope_opener
from scripts.jscpd_sweep import COMPOUND_NODES
from tests._ratchet import (
    OffenderLike,
    _read,
    budget_is_tight,
    budget_not_exceeded,
    collection_is_deterministic,
    collector_sees_the_whole_tree,
    definition_counts,
    walk,
)
from tests._ratchet import (
    report as ratchet_report,
)
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import app_trees, nodes_of, trees_under

# Every collector in this file reads the same app tree, and they are called once per metric per test that
# reads a number: the budget test reads both `offenders()` and `measurement()`, the tight test reads
_ALL_APP: frozenset[str] = frozenset()

FUNCTION_LENGTH = 60
ABC_SIZE = 30
BLOCK_LENGTH = 40

# Offender counts for one metric, plus the worst class's size. "function length"
# and "block length" are sealed (#419): the zero tests are the whole gates.
_BUDGETS = {
    "abc size": 0,
    # LOWERED 358 -> 357 (#383); 355 -> 348 (#419); 348 -> 345 (#314); 345 -> 346 (#1131);
    # 346 -> 345 (#1131 fix: removed _read_job_list, JobStore shrunk by one method).
    "largest class": 345,
}

#: The scripts/ tree: SEALED at zero by #419 (main and _run split; the rows
#: AND these records are gone -- the zero assertions are the whole gate).
_SCRIPTS_BUDGETS = {
    "largest class": 0,
    "block length": 0,
}

# Branch vocabulary: the shared scope vocabulary whole (except handlers branch
# too) plus the two that can appear without opening a block. No restatement.
_BRANCH_NODES = COMPOUND_NODES + (ast.Assert, ast.BoolOp)


@dataclass(frozen=True)
class Offender:
    metric: str
    where: str
    name: str
    size: int

    def __str__(self) -> str:
        return f"{self.metric}: {self.where} {self.name} ({self.size})"


def _span(node: ast.stmt, body: list[ast.stmt]) -> int:
    if not body:
        return 0
    return (body[-1].end_lineno or body[-1].lineno) - node.lineno + 1


def _abc_size(node: ast.AST) -> int:
    nodes = list(nodes_of(node))
    # `AnnAssign` counts. A function with thirty `x: int = ...` statements is not less complex than one with
    # thirty `x = ...`; the distinction is whether the author wrote a type, not whether the code branches.
    assignments = sum(1 for item in nodes if isinstance(item, (ast.Assign, ast.AnnAssign)))
    branches = sum(1 for item in nodes if isinstance(item, _BRANCH_NODES))
    conditions = sum(1 for item in nodes if isinstance(item, ast.comprehension))
    return round(math.sqrt(assignments**2 + branches**2 + conditions**2))


def _outer_blocks(tree: ast.AST) -> list[tuple[int, int, str]]:
    """Oversized compound statements, counting each region once.

    A 50-line ``with`` inside a ``try`` is one region; a block is kept only
    when no claimed enclosing span contains it."""
    candidates: list[tuple[int, int, int, str]] = []
    for node in nodes_of(tree):
        if not is_scope_opener(node):
            continue
        body = list(node.body)
        if not body:
            continue
        end = body[-1].end_lineno or body[-1].lineno
        candidates.append((node.lineno, end, end - node.lineno + 1, type(node).__name__))
    candidates.sort(key=lambda item: (item[0], -item[1]))

    claimed: list[tuple[int, int]] = []
    kept: list[tuple[int, int, str]] = []
    for start, end, size, label in candidates:
        if any(low <= start and end <= high for low, high in claimed):
            continue
        if size > BLOCK_LENGTH:
            kept.append((start, size, label))
        claimed.append((start, end))
    return kept


# Where each metric stops counting. ``largest class`` has no such line: its budget IS its limit, so the gate
# and the work list cannot disagree about what counts as too big.
_METRIC_LIMITS = {
    "function length": FUNCTION_LENGTH,
    "abc size": ABC_SIZE,
    "block length": BLOCK_LENGTH,
}


@cache
def _candidates(tree: ast.AST) -> list[tuple[str, int, tuple[int, str]]]:
    """Every (metric, line, (size, label)) this tree offers, over-limit or not.

    Cached per tree: the gate asks per metric, and a re-walk per ask was its cost."""
    found: list[tuple[str, int, tuple[int, str]]] = []
    for node in nodes_of(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append(("function length", node.lineno, (_span(node, node.body), node.name)))
            found.append(("abc size", node.lineno, (_abc_size(node), node.name)))
        elif isinstance(node, ast.ClassDef):
            found.append(("largest class", node.lineno, (_span(node, node.body), node.name)))
    for start, size, label in _outer_blocks(tree):
        found.append(("block length", start, (size, label)))
    return found


def _build_gate(
    candidates: Callable[[], Iterator[tuple[str, str, Any]]],
    trees: Callable[[], Iterable[tuple[Path, ast.Module]]],
) -> tuple[Callable[[str], list[Offender]], Callable[[str], int]]:
    """(offenders, measurement) for one walk, written once: the app and scripts
    halves differ only in tree, and the worse-class scan is shared, not duplicated."""

    def offenders(metric: str) -> list[Offender]:
        limit = _METRIC_LIMITS.get(metric)
        # ``largest class`` has no limit: every class is a candidate and the worst one
        # is always listed, so its size is the value the aggregate row compares.
        found: list[Offender] = []
        for candidate_metric, where, detail in candidates():
            if candidate_metric != metric:
                continue
            size, label = detail
            if limit is None or size > limit:
                found.append(Offender(metric, where, label, size))
        found.sort(key=lambda item: (-item.size, item.where))
        return found[:1] if limit is None else found

    def measurement(metric: str) -> int:
        if metric != "largest class":
            return len(offenders(metric))
        worst = 0
        for _path, tree in trees():
            for node in nodes_of(tree):
                if isinstance(node, ast.ClassDef):
                    worst = max(worst, _span(node, node.body))
        return worst

    return offenders, measurement


offenders, measurement = _build_gate(lambda: walk(_candidates), lambda: app_trees(exclude=_ALL_APP))


def _root_candidates(root: Path) -> Iterator[tuple[str, str, tuple[int, str]]]:
    """Every candidate a whole root offers, as ``(metric, where, detail)``."""
    for path, tree in trees_under(root):
        relative = path.relative_to(REPO_ROOT).as_posix()
        for metric, line, detail in _candidates(tree):
            yield metric, f"{relative}:{line}", detail


def _root_gate(root: Path) -> tuple[Callable[[str], list[Offender]], Callable[[str], int]]:
    """The offenders/measurement pair one root gate builds, written once."""

    def candidates() -> Iterator[tuple[str, str, tuple[int, str]]]:
        return _root_candidates(root)

    def trees() -> dict[Path, ast.Module]:
        return dict(trees_under(root))

    def class_trees() -> Iterator[tuple[Path, ast.Module]]:
        return iter(trees().items())

    return _build_gate(candidates, class_trees)


scripts_offenders, scripts_measurement = _root_gate(REPO_ROOT / "scripts")


#: The tests/ tree: baseline first (value-ratchet rule); fn-len SEALED at zero
#: by #419 -- its row and ledger record are gone, the zero test is the gate.
_TESTS_BUDGETS = {
    "abc size": 0,
    "largest class": 291,
    "block length": 0,
}

suite_offenders, suite_measurement = _root_gate(REPO_ROOT / "tests")


def _assert_overlong_fn() -> None:
    """The collector fires on a synthetic over-long function (65 statements)."""
    assert any(
        m == "function length" and size > FUNCTION_LENGTH
        for m, _w, (size, _n) in _candidates(ast.parse("def runner():\n" + "    x = 1\n" * 65))
    ), "a 65-statement function must be an over-length offender"


def _walked_worst(found: list[OffenderLike]) -> int:
    """The aggregate walk's own worst size; a tree with no classes has none."""
    # Both sides walk the same trees with the same _span, so this row is a smoke check, not a
    # discriminator: the tightness assertion (budget_is_tight) is what actually bites here.
    sizes = [item.size for item in found if isinstance(item, Offender)]
    return max(sizes, default=0)


def test_an_aggregate_row_disagreement_reds_naming_the_row() -> None:
    """The worst class the walk lists and the measurement must agree (#1942)."""

    def drifted(metric: str) -> int:
        return 300

    def listed(metric: str) -> list[Offender]:
        return [Offender("largest class", "pkg/x.py:9", "Big", 290)]

    gate = collection_is_deterministic(
        {"largest class": 345},
        _read((drifted, listed)),
        subject="probe",
        aggregate={"largest class": _walked_worst},
    )
    with pytest.raises(AssertionError, match="largest class: the measurement says 300.*290"):
        gate()


def test_an_aggregate_row_that_agrees_with_its_own_walk_stays_quiet() -> None:
    """The aggregate row is independent: agreeing with its own walk passes (#1942)."""

    def measured(metric: str) -> int:
        return 291

    def listed(metric: str) -> list[Offender]:
        return [Offender("largest class", "pkg/x.py:9", "Big", 291)]

    gate = collection_is_deterministic(
        {"largest class": 291},
        _read((measured, listed)),
        subject="probe",
        aggregate={"largest class": _walked_worst},
    )
    gate()


def test_an_aggregate_row_whose_walk_lists_nothing_reds_when_measured_nonzero() -> None:
    """An empty walk must measure zero; skipping it hid the old disagreement (#1942)."""

    def drifted(metric: str) -> int:
        return 300

    def nothing(metric: str) -> list[Offender]:
        return []

    gate = collection_is_deterministic(
        {"largest class": 345},
        _read((drifted, nothing)),
        subject="probe",
        aggregate={"largest class": _walked_worst},
    )
    with pytest.raises(AssertionError, match="largest class: the measurement says 300.*lists nothing"):
        gate()


def test_the_tests_budget_measurement_reaches_tests() -> None:
    """The H1 reach: the complexity ceiling now sweeps tests/, which had none.
    The real tree shows it, and the shared collector fires on a synthetic
    over-long fn in tests/."""
    assert suite_measurement("abc size") == 0
    assert suite_measurement("block length") == 0
    assert suite_measurement("largest class") == 291
    _assert_overlong_fn()


def test_zero_long_functions_in_tests() -> None:
    """Zero functions over the length limit in tests/ -- sealed, no budget row.

    The 60-line ceiling is the metric definition (_METRIC_LIMITS); the ratchet
    row and its ledger history are what seal removed, per the doctrine.
    """
    _assert_no_overlong_functions(suite_offenders("function length"), "tests")


def report() -> None:
    def headline(metric: str, shown: int, budget: int) -> str:
        unit = "" if metric == "largest class" else " offenders /"
        return f"{metric:<16} {shown:>3}{unit:<12} budget {budget:<3} [{'OVER' if shown > budget else 'ok'}]"

    ratchet_report(_BUDGETS, _read(_read((measurement, offenders))), headline=headline)


_REMEDY = (
    "Each of these is work that was already on the list; a wave that fixes one "
    "lowers the budget in `_BUDGETS` in the same commit. The target is no "
    "offenders, at which point this assertion enforces the rule on its own."
)

test_budget_is_not_exceeded = budget_not_exceeded(
    _BUDGETS, _read((measurement, offenders)), subject="metrics", remedy=_REMEDY
)
test_budget_is_tight = budget_is_tight(_BUDGETS, _read((measurement, offenders)), subject="metrics")
test_collection_is_deterministic = collection_is_deterministic(
    _BUDGETS,
    _read((measurement, offenders)),
    subject="metrics",
    aggregate={"largest class": _walked_worst},
)


def test_zero_long_blocks_in_app() -> None:
    """Zero oversized blocks in app/ -- sealed at zero, no budget row survives.

    The budget table is gone; this unconditional assertion is the whole gate.
    A violation must name its file and line: offenders() carries both.
    """
    found = offenders("block length")
    assert not found, (
        "block length: the app tree's blocks are sealed at zero -- split the "
        "offending block(s) by concept: " + "; ".join(str(o) for o in found)
    )


def _assert_no_overlong_functions(found: list[Offender], tree: str) -> None:
    """The whole sealed fn-len gate: zero, or name every offender (file+line)."""
    assert not found, (
        f"function length: the {tree} tree's functions are sealed at the "
        f"{_METRIC_LIMITS['function length']}-line ceiling -- split the "
        "offending function(s) by concept: " + "; ".join(str(o) for o in found)
    )


def test_zero_long_functions_in_app() -> None:
    """Zero functions over the length limit in app/ -- sealed, no budget row.

    _METRIC_LIMITS still states the metric definition (the per-function
    ceiling); what is deleted is the ratchet row, per the seal doctrine.
    """
    _assert_no_overlong_functions(offenders("function length"), "app")


_SCRIPTS_REMEDY = (
    "scripts/ was outside the complexity budget before #293; its baseline is the "
    "two over-long functions it shipped with. Split them and lower this budget."
)


test_scripts_budget_is_not_exceeded = budget_not_exceeded(
    _SCRIPTS_BUDGETS,
    _read((scripts_measurement, scripts_offenders)),
    subject="scripts metrics",
    remedy=_SCRIPTS_REMEDY,
)
test_scripts_budget_is_tight = budget_is_tight(
    _SCRIPTS_BUDGETS, _read((scripts_measurement, scripts_offenders)), subject="scripts metrics"
)
test_scripts_collection_is_deterministic = collection_is_deterministic(
    _SCRIPTS_BUDGETS,
    _read((scripts_measurement, scripts_offenders)),
    subject="scripts metrics",
    aggregate={"largest class": _walked_worst},
)


#: The tests/ tie to the same ratchet pattern: the baseline is fixed at the first
#: declaration and only ever lowers (value-ratchet rule).
_TESTS_REMEDY = (
    "tests/ had no complexity ceiling before this cohort; its baseline is the 11 "
    "over-long functions, 2 over-ABC functions, 1 oversized block and the 330-line "
    "class it shipped with. Split them and lower this budget."
)


test_tests_budget_is_not_exceeded = budget_not_exceeded(
    _TESTS_BUDGETS,
    _read((suite_measurement, suite_offenders)),
    subject="tests metrics",
    remedy=_TESTS_REMEDY,
)
test_tests_budget_is_tight = budget_is_tight(
    _TESTS_BUDGETS, _read((suite_measurement, suite_offenders)), subject="tests metrics"
)
test_tests_collection_is_deterministic = collection_is_deterministic(
    _TESTS_BUDGETS,
    _read((suite_measurement, suite_offenders)),
    subject="tests metrics",
    aggregate={"largest class": _walked_worst},
)


def test_the_scripts_budget_measurement_reaches_scripts() -> None:
    """The H1 reach: the complexity budget now sweeps scripts/, which had none.
    The real tree shows it, and the collector fires on a synthetic over-long fn."""
    _assert_overlong_fn()
    found = scripts_offenders("function length")
    assert not found, (
        "function length: scripts/ is sealed at the "
        f"{_METRIC_LIMITS['function length']}-line ceiling -- split the "
        "offending function(s) by concept: " + "; ".join(str(o) for o in found)
    )
    abc = scripts_offenders("abc size")
    assert not abc, (
        "abc size: scripts/ is sealed at the "
        f"{_METRIC_LIMITS['abc size']} ceiling -- split the offending "
        "function(s) by concept: " + "; ".join(str(o) for o in abc)
    )
    assert scripts_measurement("largest class") == 0


test_collector_sees_the_whole_tree = collector_sees_the_whole_tree(
    definition_counts, {"function": 500, "class": 50}, subject="metrics"
)


def test_metric_budgets_have_never_risen() -> None:
    """A raised budget satisfies the gate and the tight check.

    History lives in the hermetic ledger (``tests/_metrics_budget_ledger.py``),
    never a git invocation -- raising means rewriting it (#253).
    """
    from tests._metrics_budget_ledger import (
        _BUDGET_HISTORY,
        _SCRIPTS_BUDGET_HISTORY,
        _TESTS_BUDGET_HISTORY,
    )

    # (live table, ledger). Importing the ledger inside the gate means a missing
    # or unparseable fixture raises here -- the gate fails closed, never skips.
    _assert_ledger_agrees(_BUDGETS, _BUDGET_HISTORY, subject="app")
    _assert_ledger_agrees(_SCRIPTS_BUDGETS, _SCRIPTS_BUDGET_HISTORY, subject="scripts")
    _assert_ledger_agrees(_TESTS_BUDGETS, _TESTS_BUDGET_HISTORY, subject="tests")


def _assert_ledger_agrees(live: dict[str, int], ledger: dict[str, list[int]], *, subject: str) -> None:
    """Every live budget matches the ledger's current value, monotonic given.

    A missing record, a raised value, or a non-monotonic ledger all fail closed.
    """
    for metric, value in live.items():
        history = ledger.get(metric)
        assert history, (
            f"{subject} budget: {metric} has no record in the hermetic ledger. Add its "
            "first-declared value, or a gate with no record cannot be a ratchet."
        )
        assert history[-1] == value, (
            f"{subject} budget: {metric} is {value} in the code but {history[-1]} in the "
            "ledger. Lower (raise) the budget in the same commit that edits the ledger."
        )
        _assert_monotonic(metric, history, subject=subject)
    missing = set(ledger) - set(live)
    assert not missing, (
        f"{subject} budgets: ledger records {sorted(missing)} that the live table does not "
        "define. Delete the stale records."
    )


def _assert_monotonic(metric: str, history: list[int], *, subject: str) -> None:
    """Values never rise: each older entry is >= the next, oldest-first."""
    for older, newer in zip(history, history[1:], strict=False):
        assert older >= newer, (
            f"{subject} budget: {metric} rose from {newer} to {older} in the hermetic "
            "ledger. A budget may only fall; rewrite the offenders instead."
        )
