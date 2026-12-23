"""No test may make elapsed time an oracle (#1608).

A clock read is arrangement: hand the code a ``Timeline`` and advance it. Asserting on
a duration, or letting a short timeout decide, bets on the runner's speed.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterator
from functools import cache

import pytest

from tests._walk_primitives import nodes_of
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import offender_at
from tests.invariants._clock_family import (
    DURATION_INSTRUMENTS,
    ELAPSED_MEMBERS,
    clock_read,
    from_imports,
    module_roots,
)
from tests.invariants._timing_surface import Clocks, assignments, surface_paths
from tests.invariants._timing_surface import test_trees as _test_trees
from tests.rules import Bites, Registry, Rule, RuleScope

# The gate has no exemption table: it sealed at zero (#1606), so an elapsed-time
# assertion has no sanctioned spelling anywhere in the suite.
_ELAPSED = " asserts on elapsed time: hand the code a Timeline and assert the state it produced (#1608)"
_TIMED = " decides on a timeout: await the observable it was waiting for, unconditionally (#1608)"
_TIMING_SURFACE_PATHS = surface_paths()
_ELAPSED_TIMING_SCOPE = RuleScope(paths=_TIMING_SURFACE_PATHS, trees=lambda: _test_trees())


def _test_home_of(path: pathlib.Path) -> pathlib.Path:
    """The nearest ancestor directory named ``tests``: the surface path's home."""
    for parent in path.parents:
        if parent.name == "tests":
            return parent
    raise AssertionError(f"{path} has no tests home in the timing surface")


#: One test home per surface root, derived from the surface itself: the clean
#: check runs per home so no single test walks (and parses) the whole tree.
_TEST_HOMES = tuple(sorted({_test_home_of(path) for path in _TIMING_SURFACE_PATHS}))


@cache
def _clock_parts(tree: ast.Module) -> tuple[frozenset[str], frozenset[str]]:
    """Clock roots and names for ``tree``, computed once per tree.

    Roots and names are identical for every module scope; only ``elapsed`` is
    per-function, so this avoids re-walking the module per function."""
    return (
        frozenset(module_roots(tree, "time")),
        frozenset(from_imports(tree, frozenset({"time"}), ELAPSED_MEMBERS)),
    )


def _clocks(tree: ast.Module) -> Clocks:
    """The clock readings ``tree`` can make and the names it binds to a duration."""
    roots, names = _clock_parts(tree)
    return Clocks(roots=set(roots), names=set(names))


def _clockish(node: ast.expr, clocks: Clocks) -> bool:
    """A clock read, an alias over one, an instrument duration, or a name holding a duration."""
    if isinstance(node, ast.Name) and node.id in clocks.elapsed:
        return True
    return clock_read(node, ELAPSED_MEMBERS, clocks.roots, clocks.names)


def _durations(value: ast.AST) -> Iterator[ast.BinOp]:
    """Every subtraction in ``value``: the shape an elapsed duration is written as."""
    for node in nodes_of(value):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
            yield node


def _instrument(node: ast.AST) -> bool:
    """A call to a duration instrument: its own result is an elapsed time, not a state."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in DURATION_INSTRUMENTS
    )


def _duration_expr(value: ast.expr | None, clocks: Clocks) -> bool:
    """Whether ``value`` is an elapsed duration: an instrument call, a difference, or a name."""
    if value is None:
        return False
    if _instrument(value):
        return True
    if isinstance(value, ast.Name) and value.id in clocks.elapsed:
        return True
    return any(_clockish(node.left, clocks) or _clockish(node.right, clocks) for node in _durations(value))


def _seed_elapsed(fn: ast.AST, clocks: Clocks) -> None:
    """Follow a duration through re-bindings so ``spent = t2 - t1`` is caught one line later."""
    for _ in range(3):
        for target, value in assignments(fn):
            if _duration_expr(value, clocks):
                clocks.elapsed.add(target)


def _is_approx(call: ast.Call) -> bool:
    """``pytest.approx`` / a bare ``approx`` call."""
    if isinstance(call.func, ast.Attribute):
        return call.func.attr == "approx"
    return isinstance(call.func, ast.Name) and call.func.id == "approx"


def _claim(test: ast.expr, clocks: Clocks) -> str | None:
    """The duration claim ``test`` makes, or None when it asserts on state only."""
    if any(_instrument(node) for node in nodes_of(test)):
        return _ELAPSED
    if any(
        isinstance(node, ast.Call) and _is_approx(node) and any(_clockish(arg, clocks) for arg in node.args)
        for node in nodes_of(test)
    ):
        return _ELAPSED
    if any(
        isinstance(node, ast.BinOp)
        and isinstance(node.op, (ast.Div, ast.FloorDiv))
        and _clockish(node.left, clocks)
        and _clockish(node.right, clocks)
        for node in nodes_of(test)
    ):
        return _ELAPSED
    if any(isinstance(node, ast.Name) and node.id in clocks.elapsed for node in nodes_of(test)):
        return _ELAPSED
    if any(_clockish(node.left, clocks) or _clockish(node.right, clocks) for node in _durations(test)):
        return _ELAPSED
    return None


def assert_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Every assert in ``tree`` whose claim is a duration rather than a state.

    Only ``assert`` counts: a clock read that BOUNDS a poll loop is a hang guard and
    one that seeds state is arrangement. The failure message is never read.
    """
    clocks = _clocks(tree)
    scopes: list[tuple[ast.AST, Clocks]] = [(tree, clocks)]
    for node in nodes_of(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local = _clocks(tree)
            _seed_elapsed(node, local)
            scopes.append((node, local))
    found: dict[int, str] = {}
    for scoped, readings in scopes:
        for node in nodes_of(scoped):
            if isinstance(node, ast.Assert) and id(node) not in found:
                claim = _claim(node.test, readings)
                if claim is not None:
                    found[id(node)] = offender_at(path, node, claim)
    return list(found.values())


def _timed(call: ast.Call) -> bool:
    """A wait/result call carrying a positive timeout: a decision made by a clock."""
    values = list(call.args) + [kw.value for kw in call.keywords if kw.arg in (None, "timeout")]
    return isinstance(call.func, ast.Attribute) and any(
        isinstance(value, ast.Constant) and isinstance(value.value, (int, float)) and value.value > 0
        for value in values
    )


def _is_timeout_raises(node: ast.With) -> bool:
    """A ``with pytest.raises(TimeoutError)`` block: the raised timeout is the claim."""
    return any(
        isinstance(item.context_expr, ast.Call)
        and isinstance(item.context_expr.func, ast.Attribute)
        and item.context_expr.func.attr == "raises"
        and any(getattr(arg, "id", None) == "TimeoutError" for arg in item.context_expr.args)
        for item in node.items
    )


def timed_outcome_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """``assert not x.wait(timeout)`` and a ``TimeoutError`` that is the expected result.

    A positive hand-off bound (``assert event.wait(5)``) is how a test bounds itself;
    the lie is treating the absence of the observable inside a window as the claim.
    """
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assert)
            and isinstance(node.test, ast.UnaryOp)
            and isinstance(node.test.op, ast.Not)
        ):
            if any(isinstance(call, ast.Call) and _timed(call) for call in ast.walk(node.test)):
                found.append(offender_at(path, node, _TIMED))
        if isinstance(node, ast.With) and _is_timeout_raises(node):
            if any(isinstance(call, ast.Call) and _timed(call) for call in ast.walk(node)):
                found.append(offender_at(path, node, _TIMED))
    return found


_NO_ELAPSED_BITES = (
    Bites(
        "import time\ndef test_x():\n    start = time.perf_counter()\n    work()\n"
        "    assert time.perf_counter() - start < 1.0\n",
        "asserts on elapsed time",
    ),
    # The probed blind spot (#1608): an aliased module is the same clock.
    Bites(
        "import time as _t\ndef test_x():\n    start = _t.perf_counter()\n    work()\n"
        "    assert _t.perf_counter() - start < 1.0\n",
        "asserts on elapsed time",
    ),
    # The second blind spot: monotonic deltas are the same flake seed.
    Bites(
        "import time\ndef test_x():\n    start = time.monotonic()\n    work()\n"
        "    assert time.monotonic() - start < 0.5\n",
        "asserts on elapsed time",
    ),
    Bites(
        "import pytest\nimport time\ndef test_x():\n    start = time.time()\n    work()\n"
        "    assert time.time() - start == pytest.approx(0.5)\n",
        "asserts on elapsed time",
    ),
    Bites(
        "from time import perf_counter\ndef test_x():\n    start = perf_counter()\n"
        "    work()\n    assert perf_counter() - start < 1\n",
        "asserts on elapsed time",
    ),
    Bites(
        "import time\ndef test_x():\n    start = time.process_time()\n    work()\n"
        "    assert time.process_time() - start < 1\n",
        "asserts on elapsed time",
    ),
    # A duration followed through one re-binding is the same claim.
    Bites(
        "import time\ndef test_x():\n    start = time.perf_counter()\n    work()\n"
        "    spent = time.perf_counter() - start\n    assert spent < 1\n",
        "asserts on elapsed time",
    ),
    # A duration instrument inline is the same elapsed-time claim as a delta (#1608).
    Bites(
        "from tests._clocks import cpu_seconds\ndef test_x():\n"
        "    assert cpu_seconds(lambda: work()) < 0.5\n",
        "asserts on elapsed time",
    ),
    # Bound to a name, the instrument's duration must seed the elapsed set (#1608).
    Bites(
        "from tests._clocks import cpu_seconds\ndef test_x():\n"
        "    elapsed = cpu_seconds(lambda: work())\n    assert elapsed < 0.5\n",
        "asserts on elapsed time",
    ),
)

_NO_ELAPSED_CLEAN = (
    "from tests._clocks import Timeline\n"
    "def test_x():\n"
    "    timeline = Timeline()\n"
    "    timeline.advance(30)\n"
    "    assert cache.get('k') is None\n",
    "from tests._clocks import arrange_clock, advance_clock\n"
    "def test_x():\n"
    "    state, clock = arrange_clock()\n"
    "    advance_clock(state, 5)\n"
    "    assert deadline.remaining(clock()) == 25\n",
    "from tests._clocks import await_until\n"
    "async def test_x():\n"
    "    await await_until(lambda: job.done, 'the job finished')\n"
    "    assert job.status == 'done'\n",
    "def test_x():\n    assert extract_calls == items\n",
    # An arrangement read the test never asserts on.
    "import time\ndef test_x():\n    now = time.monotonic()\n"
    "    gate = Gate(clock=lambda: now)\n    assert gate.is_open()\n",
    # A raw read asserted bare is not an elapsed duration.
    "import time\ndef test_x():\n    now = time.monotonic()\n    assert now > 0\n",
    # A duration quoted in a failure MESSAGE is not the claim.
    "import time\ndef test_x():\n    start = time.monotonic()\n"
    "    assert job.done, f'{time.monotonic() - start}s'\n",
    # Measuring a duration without asserting on it is arrangement, not an oracle.
    "from tests._clocks import cpu_seconds\ndef test_x():\n"
    "    cost = cpu_seconds(lambda: work())\n    log(cost)\n    assert state == 'done'\n",
)

_TIMED_BITES = (
    Bites(
        "import threading\ndef test_x():\n    event = threading.Event()\n    assert not event.wait(0.05)\n",
        "decides on a timeout",
    ),
    Bites(
        "import pytest\ndef test_x():\n    future = pool.submit(work)\n"
        "    with pytest.raises(TimeoutError):\n        future.result(timeout=1)\n",
        "decides on a timeout",
    ),
)

_TIMED_CLEAN = (
    # A positive hand-off bound is how a test may bound itself.
    "import threading\ndef test_x():\n    event = threading.Event()\n    assert event.wait(5)\n",
    "def test_x():\n    assert future.result() is None\n",
    "import pytest\ndef test_x():\n    with pytest.raises(AdmissionRefused):\n        admit(want)\n",
)

RULES = Registry(
    (
        Rule(
            name="tests-assert-no-elapsed-time",
            find=assert_offenders,
            summary="an assertion on elapsed time is a bet on the runner's speed",
            scope=_ELAPSED_TIMING_SCOPE,
            surface=_TIMING_SURFACE_PATHS,
            proof_path=REPO_ROOT / "tests" / "_synthetic.py",
            bite=lambda: _NO_ELAPSED_BITES,
            clean=lambda: _NO_ELAPSED_CLEAN,
        ),
        Rule(
            name="tests-decide-nothing-on-a-timeout",
            find=timed_outcome_offenders,
            summary="a short timeout may bound a wait, never prove that nothing happened",
            scope=_ELAPSED_TIMING_SCOPE,
            surface=_TIMING_SURFACE_PATHS,
            proof_path=REPO_ROOT / "tests" / "_synthetic.py",
            bite=lambda: _TIMED_BITES,
            clean=lambda: _TIMED_CLEAN,
        ),
    )
)
test_rules_clean, test_rules_bite = RULES.as_tests()


@pytest.mark.parametrize("home", _TEST_HOMES, ids=[str(home.relative_to(REPO_ROOT)) for home in _TEST_HOMES])
def test_no_elapsed_time_assertions(home: pathlib.Path) -> None:
    """Every test proves behavior from state, never a duration -- checked per test home."""
    trees = tuple((path, tree) for path, tree in _test_trees() if _test_home_of(path) == home)
    assert trees, f"the timing surface has no modules under {home}: a vacuous pass"
    for rule in RULES.rules:
        rule.check_clean(trees)


def _install_scratch_timing_surface(tmp_path, monkeypatch, *, make_tests: bool = False):
    from tests.invariants import _timing_surface
    from tests.release._scratch_repo import stand_up

    repo = stand_up(tmp_path / "repo")
    if make_tests:
        (repo / "tests").mkdir()
    monkeypatch.setattr(_timing_surface, "REPO_ROOT", repo)
    monkeypatch.setattr(_timing_surface, "_test_homes", lambda: (repo / "tests",))
    _timing_surface.test_trees.cache_clear()
    return repo


def test_the_surface_reads_committed_blobs_not_half_written_worktree_files(tmp_path, monkeypatch):
    """A sibling worker's mid-write file cannot reach the parser; a committed error still does."""
    from tests.invariants import _timing_surface
    from tests.release._scratch_repo import commit, write

    repo = _install_scratch_timing_surface(tmp_path, monkeypatch)
    write(repo / "tests" / "test_good.py", "value = 1\n")
    commit(repo, "one good module")
    try:
        # The worktree is shared: a sibling xdist worker is mid-write right now.
        write(repo / "tests" / "test_half_written.py", "def broken(:\n")
        trees = _timing_surface.test_trees()
        assert [path.name for path, _ in trees] == ["test_good.py"], "the live worktree leaked into the parse"
        # CONTROL: the same text, committed, still reaches the parser and reds.
        write(repo / "tests" / "test_broken.py", "def broken(:\n")
        commit(repo, "a committed syntax error")
        _timing_surface.test_trees.cache_clear()
        with pytest.raises(SyntaxError):
            _timing_surface.test_trees()
    finally:
        _timing_surface.test_trees.cache_clear()


def test_the_surface_refuses_an_empty_enumeration_as_vacuous(tmp_path, monkeypatch):
    """An empty test home enumerates nothing: a vacuous pass is named, never returned."""
    from tests.invariants import _timing_surface

    _install_scratch_timing_surface(tmp_path, monkeypatch, make_tests=True)
    try:
        with pytest.raises(AssertionError, match="vacuous pass"):
            _timing_surface.test_trees()
    finally:
        _timing_surface.test_trees.cache_clear()


def test_the_surface_names_a_git_failure_instead_of_reading_it_as_empty(monkeypatch):
    """git unable to enumerate is a named error, not an empty surface."""
    from tests.invariants import _timing_surface

    monkeypatch.setattr(_timing_surface, "run_git", lambda *args, **kwargs: None)
    _timing_surface.test_trees.cache_clear()
    try:
        with pytest.raises(AssertionError, match="git could not enumerate"):
            _timing_surface.test_trees()
    finally:
        _timing_surface.test_trees.cache_clear()
