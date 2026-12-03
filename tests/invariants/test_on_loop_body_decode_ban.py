"""The synchronous body decoder has no async caller: async frames await its door.

Textual containment only -- a sync helper merely *called from* an async frame needs
flow analysis and is out of reach.
"""

from __future__ import annotations

import ast
import pathlib

from tests._walk_primitives import (
    canonical_tree,
    get_test_roots,
    nodes_of,
    parent_map,
    python_bearing_roots,
    trees_under,
)
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import call_offenders, offender_at, resolved_call_name
from tests.rules import Bites, Registry, Rule, Silent

#: The synchronous whole-body decode: forbidden inside an async frame.
_RAW = "decode_body"
#: Its off-loop twin: only an ``await`` inside an async frame is correct.
_DOOR = "decode_body_off_loop"
#: The module the door lives in, for the premise that the rule is armed at all.
_DOOR_MODULE = "packages/core/src/crawlutron/transport/body_decode.py"
#: Shared message half; the remedy is in every offender so the fix is in the output.
_RAW_REMEDY = f"{_RAW} decodes the whole body on the calling thread; await {_DOOR}"
#: The awaited-door message half, for the sync-def spelling.
_DOOR_REMEDY = f"{_DOOR} is awaited in a sync def; await {_DOOR}"

#: A test home proving the door, never shipping a caller: spared by path.
_TEST_HOMES = tuple(REPO_ROOT / home for home in get_test_roots())


def _is_test_module(path: pathlib.Path) -> bool:
    """Whether ``path`` is inside a declared test home."""
    return any(path.is_relative_to(home) for home in _TEST_HOMES)


def _leaf(tree: ast.Module, call: ast.Call) -> str:
    """The called name's last segment, import aliases already resolved."""
    return resolved_call_name(tree, call).rsplit(".", 1)[-1]


def _in_async_frame(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    """Whether ``node`` sits textually inside an ``async def``.

    A lambda or nested sync def inside an async frame still runs there, so the walk
    climbs past them to the nearest function owner that decides the frame."""
    owner = parents.get(id(node))
    while owner is not None:
        if isinstance(owner, ast.AsyncFunctionDef):
            return True
        owner = parents.get(id(owner))
    return False


def _sync_decode_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Raw decodes inside async frames, and awaited doors in sync ones."""
    if _is_test_module(path):
        return []
    parents = parent_map(tree)
    found = call_offenders(
        tree,
        path,
        lambda call: _leaf(tree, call) == _RAW and _in_async_frame(call, parents),
        _RAW_REMEDY,
    )
    found.extend(
        offender_at(path, node, _DOOR_REMEDY)
        for node in nodes_of(tree)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and _leaf(tree, node.value) == _DOOR
        and not _in_async_frame(node, parents)
    )
    return found


def _scanned_modules(*, exclude: frozenset[str] = frozenset()) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """Every module under a python-bearing root; test homes are spared by the detector."""
    return tuple(
        (path, tree)
        for root in python_bearing_roots()
        for path, tree in trees_under(REPO_ROOT / root)
        if path.name not in exclude
    )


#: What the rule claims: every module under a python-bearing root, test homes included.
_SURFACE_PATHS = tuple(path for path, _ in _scanned_modules())


def _door_is_armed() -> None:
    """The two names must exist where the rule claims, or a rename arms nothing."""
    door = REPO_ROOT / _DOOR_MODULE
    root = pathlib.Path(_DOOR_MODULE).parts[0]
    assert root in python_bearing_roots(), f"the scan roots miss {_DOOR_MODULE}"
    defined = {
        node.name
        for node in ast.walk(canonical_tree(door))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {_RAW, _DOOR} <= defined, f"{door} no longer defines both {_RAW!r} and {_DOOR!r}"


NO_SYNC_DECODE_ON_THE_LOOP = Rule(
    name="no-sync-body-decode-on-the-loop",
    find=_sync_decode_offenders,
    scope=_scanned_modules,
    surface=_SURFACE_PATHS,
    premise=_door_is_armed,
    summary=(
        "decode_body runs a whole-body decode on the calling thread, so an async frame must "
        f"await {_DOOR} instead. Textual containment only: a sync helper called from an "
        "async frame needs flow analysis and is out of reach."
    ),
    bite=lambda: (
        # Row 1: the shape this gate exists for.
        Bites(
            "async def f(body):\n    return decode_body(body, None)\n",
            marker=_RAW_REMEDY,
        ),
        # Row 5: an await in a sync def is a runtime bug, door or not.
        Bites(
            "def f(body):\n    return await decode_body_off_loop(body, None)\n",
            marker=_DOOR_REMEDY,
        ),
        # Row 6: a helper *defined inside* an async frame still runs on the loop.
        Bites(
            "async def outer(body):\n"
            "    def helper():\n"
            "        return decode_body(body, None)\n"
            "    return helper()\n",
            marker=_RAW_REMEDY,
        ),
    ),
    clean=lambda: (
        # Row 2: a sync helper inside a threading hop is the legitimate caller.
        Silent("def f(body):\n    return decode_body(body, None)\n"),
        # Row 3: the awaited door in an async frame.
        "async def f(body):\n    return await decode_body_off_loop(body, None)\n",
        # Row 4: a test home proves the door; it ships no caller.
        Silent(
            "async def f(body):\n    return decode_body(body, None)\n",
            at=REPO_ROOT / "tests" / "_probe_decode_caller.py",
        ),
    ),
)

RULES = Registry((NO_SYNC_DECODE_ON_THE_LOOP,))


def test_no_rule_violations() -> None:
    RULES.check_all_clean()


def test_every_rule_has_a_working_bite() -> None:
    RULES.check_all_bite()
