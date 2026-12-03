"""No test may wait out a fixed sleep, and no marker may outlive its sleeps (#1608).

``fast_sleeps`` neuters an unmarked sleep, so it is no hold; a real duration belongs to a
``real_sleeps`` test, or a helper it drives, whose subject IS time.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterator

import pytest

from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import offender_at
from tests.invariants._clock_family import from_imports, marker_spelled, module_roots
from tests.invariants._timing_surface import HARNESS, Clocks, assignments, scope
from tests.invariants._timing_surface import test_trees as _test_trees
from tests.rules import Bites, Registry, Rule, Silent, Trips

_SLEEP = " waits out a fixed sleep: await a real signal or yield with sleep(0) (#1608)"
_DEAD = " marks real_sleeps but contains no sleep: a marker with no referent is a dead exemption (#1608)"
_TIMING_SURFACE_PATHS = tuple(path for path, _ in _test_trees())


def _sleep_clocks(tree: ast.Module) -> Clocks:
    """The maps a sleep detector needs: ``asyncio`` and ``time`` roots, the ``sleep`` name."""
    return Clocks(
        roots=module_roots(tree, "time") | module_roots(tree, "asyncio"),
        names=from_imports(tree, frozenset({"time", "asyncio"}), frozenset({"sleep"})),
    )


def _is_sleep(call: ast.Call, clocks: Clocks) -> bool:
    """``asyncio.sleep``/``time.sleep``, however the module or member was bound."""
    func = call.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id in clocks.roots and func.attr == "sleep"
    return isinstance(func, ast.Name) and func.id in clocks.names


def _positive_delay(call: ast.Call, constants: dict[str, ast.expr | None], fn: ast.AST) -> bool:
    """A fixed, positive sleep duration, literal or bound to a constant."""
    args = list(call.args) + [kw.value for kw in call.keywords if kw.arg in (None, "delay")]
    if not args:
        return False
    value: ast.expr | None = args[0]
    if isinstance(value, ast.Name):
        value = dict(assignments(fn)).get(value.id, constants.get(value.id))
    return (
        isinstance(value, ast.Constant)
        and isinstance(value.value, (int, float))
        and not isinstance(value.value, bool)
        and value.value > 0
    )


def _positive_sleeps(root: ast.AST) -> list[ast.Call]:
    """Every recognized sleep under ``root`` whose delay is a fixed positive value, once each."""
    clocks = _sleep_clocks(root if isinstance(root, ast.Module) else ast.Module(body=[], type_ignores=[]))
    constants = dict(assignments(root))
    found: dict[int, ast.Call] = {}
    for node in ast.walk(root):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for call in ast.walk(node):
            if (
                isinstance(call, ast.Call)
                and _is_sleep(call, clocks)
                and _positive_delay(call, constants, node)
            ):
                found[id(call)] = call
    return list(found.values())


def _any_sleeps(root: ast.AST) -> list[ast.Call]:
    """Every recognized ``sleep`` call under ``root``, whatever the delay argument is."""
    clocks = _sleep_clocks(root if isinstance(root, ast.Module) else ast.Module(body=[], type_ignores=[]))
    return [node for node in ast.walk(root) if isinstance(node, ast.Call) and _is_sleep(node, clocks)]


def _loop_ids(tree: ast.Module) -> set[int]:
    """Ids of every node inside a loop: a poll interval is not a fixed hand-off."""
    loops = (ast.For, ast.AsyncFor, ast.While)
    return {id(child) for node in ast.walk(tree) if isinstance(node, loops) for child in ast.walk(node)}


def _marked_defs(tree: ast.Module) -> Iterator[tuple[ast.AST, ast.AST | None]]:
    """Every def/class carrying the marker with its parent class, tests or not."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            if marker_spelled(node, "real_sleeps"):
                yield node, None
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and marker_spelled(
                    child, "real_sleeps", node
                ):
                    yield child, node
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and marker_spelled(
            node, "real_sleeps"
        ):
            yield node, None


def _defs_by_name(tree: ast.Module) -> dict[str, list[ast.AST]]:
    """Every module-level def and class method, keyed by its own name and its class name."""
    defs: dict[str, list[ast.AST]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defs.setdefault(child.name, []).append(child)
                    defs.setdefault(node.name, []).append(child)
    return defs


def _referenced_names(node: ast.AST) -> set[str]:
    """Bare names, attribute tails and parameter names a def uses or hands on."""
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
        elif isinstance(child, ast.arg):
            names.add(child.arg)
    return names


def _sanctioned_defs(tree: ast.Module) -> dict[int, ast.AST]:
    """The marked defs plus every helper they reach: only those sleeps run real."""
    defs = _defs_by_name(tree)
    reached: dict[int, ast.AST] = {}
    pending: list[ast.AST] = []
    for node, _parent in _marked_defs(tree):
        if isinstance(node, ast.ClassDef):
            pending.extend(
                child for child in node.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
        else:
            pending.append(node)
    while pending:
        node = pending.pop()
        if id(node) in reached:
            continue
        reached[id(node)] = node
        pending.extend(candidate for name in _referenced_names(node) for candidate in defs.get(name, ()))
    return reached


def _sanctioned_ids(tree: ast.Module) -> set[int]:
    """Ids of every node inside a sanctioned def: sleeps the marker keeps real.

    The exemption follows the marker to the helpers a marked test actually drives;
    an unrelated sleep in the same module still runs under ``fast_sleeps``.
    """
    return {id(child) for node in _sanctioned_defs(tree).values() for child in ast.walk(node)}


def harness_still_sleeps() -> None:
    """The harness exclusion is live only while the harness it names still sleeps.

    A path-keyed exemption that outlives its referent silently becomes a hole, so
    this premise fails both when the file vanishes and when it stops sleeping.
    """
    path = REPO_ROOT / "tests" / HARNESS
    if not path.is_file():
        raise AssertionError(f"tests/{HARNESS}: the exclusion names a file that no longer exists (#1608)")
    if not _positive_sleeps(canonical_tree(path)):
        raise AssertionError(
            f"tests/{HARNESS}: the exclusion outlived its referent -- the harness no longer sleeps, "
            "so delete the exclusion (#1608)"
        )


def sleep_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """A fixed sleep in a test home, outside a loop and outside the marker's sanction.

    ``fast_sleeps`` turns an unmarked sleep into a no-op, so it cannot be the hold it
    looks like. The harness is excluded because dispatching sleeps is its job.
    """
    if path == REPO_ROOT / "tests" / HARNESS:
        return []
    loops, marked = _loop_ids(tree), _sanctioned_ids(tree)
    found = {
        id(call): offender_at(path, call, _SLEEP)
        for call in _positive_sleeps(tree)
        if id(call) not in marked and id(call) not in loops
    }
    return list(found.values())


def dead_marker_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """A ``real_sleeps`` marker in a module with no sleep at all under it names nothing.

    A marked test calling production code may sleep there, so only a marker on a
    call-free assertion is provably dead.
    """
    if _any_sleeps(tree):
        return []
    return [
        offender_at(path, node, _DEAD)
        for node, _parent in _marked_defs(tree)
        if not any(isinstance(child, ast.Call) for child in ast.walk(node))
    ]


RULES = Registry(
    (
        Rule(
            name="tests-wait-out-no-fixed-sleep",
            find=sleep_offenders,
            summary="a fixed sleep that lets something happen is a guess about scheduling",
            scope=scope,
            surface=_TIMING_SURFACE_PATHS,
            proof_path=REPO_ROOT / "tests" / "_synthetic.py",
            premise=harness_still_sleeps,
            bite=lambda: (
                Bites(
                    "import asyncio\nasync def test_x():\n    asyncio.create_task(work())\n"
                    "    await asyncio.sleep(0.05)\n    assert state\n",
                    "waits out a fixed sleep",
                ),
                Bites(
                    "import time\ndef test_x():\n    start()\n    time.sleep(0.1)\n    assert state\n",
                    "waits out a fixed sleep",
                ),
                Bites(
                    "from asyncio import sleep as pause\nasync def test_x():\n"
                    "    await pause(0.2)\n    assert state\n",
                    "waits out a fixed sleep",
                ),
                # An aliased module is the same sleep.
                Bites(
                    "import asyncio as aio\nasync def test_x():\n"
                    "    await aio.sleep(0.5)\n    assert state\n",
                    "waits out a fixed sleep",
                ),
                # A delay bound to a constant is still a fixed delay.
                Bites(
                    "import asyncio\nDELAY = 0.3\nasync def test_x():\n"
                    "    await asyncio.sleep(DELAY)\n    assert state\n",
                    "waits out a fixed sleep",
                ),
                # The marker is per test (conftest fast_sleeps is per node): a sleep in
                # an unmarked sibling of the same module still runs neutered.
                Trips(
                    "import asyncio\nimport pytest\n@pytest.mark.real_sleeps\nasync def test_x():\n"
                    "    await asyncio.sleep(0.05)\n    assert state\n\nasync def test_y():\n"
                    "    await asyncio.sleep(0.05)\n    assert state\n",
                    1,
                ),
            ),
            clean=lambda: (
                Silent(
                    "import time\ndef pytest_sessionfinish(session):\n    time.sleep(0.05)\n",
                    at=REPO_ROOT / "tests" / HARNESS,
                ),
                "import asyncio\nasync def test_x():\n    await asyncio.sleep(0)\n    assert state\n",
                # A poll with an interval is bounded by its loop, not by the delay.
                "import asyncio\nasync def test_x():\n    while not done():\n"
                "        await asyncio.sleep(0.01)\n    assert done()\n",
                # The marker sanctions the duration: a container-width probe needs real overlap.
                "import asyncio\nimport pytest\n@pytest.mark.real_sleeps\nasync def test_x():\n"
                "    await asyncio.sleep(0.05)\n    assert overlap <= 2\n",
                # A double's delay is a parameter, not a fixed hand-off.
                "import asyncio\nasync def _slow(delay: float) -> None:\n    await asyncio.sleep(delay)\n",
                # A module's marked test keeps its own helper's duration real.
                "import asyncio\nimport pytest\n@pytest.mark.real_sleeps\nasync def test_x():\n"
                "    await _stub()\n    assert state\n\nasync def _stub():\n"
                "    await asyncio.sleep(0.05)\n",
            ),
        ),
        Rule(
            name="real-sleeps-markers-stay-live",
            find=dead_marker_offenders,
            summary="the one sanctioned duration is a sleep that is still there",
            scope=scope,
            surface=_TIMING_SURFACE_PATHS,
            proof_path=REPO_ROOT / "tests" / "_synthetic.py",
            bite=lambda: Bites(
                "import pytest\n@pytest.mark.real_sleeps\ndef test_x():\n    assert True\n",
                "marks real_sleeps but contains no sleep",
            ),
            clean=lambda: (
                "import pytest\nfrom asyncio import sleep\n@pytest.mark.real_sleeps\nasync def test_x():\n"
                "    await sleep(0.05)\n",
                "def test_x():\n    assert True\n",
            ),
        ),
    )
)


def test_no_poll_interval_or_marker_outlives_its_sleep() -> None:
    """No unmarked fixed sleep survives, and no marker is left with nothing to make real."""
    RULES.check_all_clean()


def test_the_harness_exclusion_flags_its_own_death(tmp_path: pathlib.Path, monkeypatch) -> None:
    """The one path-keyed exemption reddens when its file vanishes or stops sleeping (#1608)."""
    import sys

    gate = sys.modules[__name__]
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    with pytest.raises(AssertionError, match="no longer exists"):
        harness_still_sleeps()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / HARNESS).write_text("def session() -> None:\n    return None\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="outlived its referent"):
        harness_still_sleeps()


def test_every_clause_has_a_working_bite() -> None:
    """Each clause reddens on its own violation shape and names file and line (#1608)."""
    RULES.check_all_bite()
