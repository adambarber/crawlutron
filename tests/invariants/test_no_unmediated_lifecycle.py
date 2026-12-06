"""The lifecycle census pins raw spawn/stop sites and every consumer of the lifecycle door.

The doors admit the operations; this gate counts who else reaches them, by file and line. A
widening is a re-seed reviewed as a detector change, never a quiet bump.
"""

from __future__ import annotations

import ast
import pathlib
from functools import cache

import pytest

from tests._walk_primitives import SCAN_ROOTS
from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import (
    canonical_tree,
    nodes_of,
    offender_at,
    parent_map,
    parsed_source,
    resolved_call_name,
    resolved_expr_name,
)
from tests.invariants._lifecycle_door import (
    DOOR_CALL_MESSAGE,
    DOOR_TEST_FILES,
    LIFECYCLE_DOOR,
    PROBE_PATH,
    door_called,
    door_modules,
    is_door_file,
    is_door_origin,
)
from tests.invariants._lifecycle_retire import retire_rows
from tests.invariants._shared import _module_definition_index

_SPAWN_LEAVES = frozenset({"create_task", "ensure_future"})
_MONKEY_LEAVES = frozenset({"setattr", "setitem"})
_SEAM_TOKENS = (
    "shutdown",
    "close",
    "aclose",
    "cancel",
    "stop",
    "drain",
    "create_task",
    "ensure_future",
    "retire",
)
_NOOP_TOKENS = ("noop", "no_op", "null", "stub")
_MOCK_LEAVES = frozenset({"Mock", "MagicMock", "AsyncMock", "coroutine"})


def _leaf(call: ast.Call) -> str:
    func = call.func
    return getattr(func, "id", None) or getattr(func, "attr", None) or ""


def _call_name(tree: ast.Module, call: ast.Call) -> str:
    return resolved_call_name(tree, call)


def _resolved_leaf(tree: ast.Module, call: ast.Call) -> str:
    return _call_name(tree, call).rsplit(".", 1)[-1]


def _in_admitted(tree: ast.Module, node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    current = parents.get(id(node))
    while current is not None:
        if isinstance(current, ast.ClassDef) and "taskscope" in current.name.lower():
            return True
        if isinstance(current, (ast.With, ast.AsyncWith)):
            for item in current.items:
                context = item.context_expr
                name = (
                    _call_name(tree, context)
                    if isinstance(context, ast.Call)
                    else resolved_expr_name(tree, context)
                )
                if "taskscope" in name.lower().replace("_", ""):
                    return True
        current = parents.get(id(current))
    return False


def _spawn_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    relative = relative_posix(path)
    if is_door_file(relative) or relative in DOOR_TEST_FILES:
        return []
    parents = parent_map(tree)
    return [
        offender_at(path, node, "unmediated task spawn")
        for node in nodes_of(tree)
        if isinstance(node, ast.Call)
        and _resolved_leaf(tree, node) in _SPAWN_LEAVES
        and not _in_admitted(tree, node, parents)
    ]


def _retire_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return retire_rows(tree, path, door_modules(_module_paths()))


def _literal(expr: ast.AST) -> str:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    return ""


def _is_noop(expr: ast.AST) -> bool:
    if isinstance(expr, ast.Name):
        return any(token in expr.id.lower() for token in _NOOP_TOKENS) or expr.id == "None"
    if isinstance(expr, ast.Constant):
        return expr.value is None or isinstance(expr.value, type(Ellipsis))
    if isinstance(expr, ast.Lambda):
        body = expr.body
        if isinstance(body, ast.Constant):
            return body.value is None or isinstance(body.value, type(Ellipsis))
        return isinstance(body, ast.Name) and body.id == "None"
    if isinstance(expr, ast.Call):
        return _leaf(expr) in _MOCK_LEAVES
    return False


def _is_bare_spawn_replacement(tree: ast.Module, expr: ast.AST) -> bool:
    if not isinstance(expr, ast.Name):
        return False
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == expr.id
        and any(
            isinstance(inner, ast.Call) and _resolved_leaf(tree, inner) in _SPAWN_LEAVES
            for inner in nodes_of(node)
        )
        for node in nodes_of(tree)
    )


def _substitution_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    offenders: list[str] = []
    for node in nodes_of(tree):
        if not isinstance(node, ast.Call) or len(node.args) < 3:
            continue
        name = _call_name(tree, node)
        if "monkeypatch" not in name.lower() or _leaf(node) not in _MONKEY_LEAVES:
            continue
        target = _literal(node.args[1]).lower()
        if not any(token in target for token in _SEAM_TOKENS):
            continue
        replacement = node.args[2]
        if _is_noop(replacement) or _is_bare_spawn_replacement(tree, replacement):
            offenders.append(offender_at(path, node, "lifecycle seam substituted"))
    return offenders


_DETECTORS = {
    "spawn": _spawn_offenders,
    "retire": _retire_offenders,
    "substitution": _substitution_offenders,
}
_GROUPS = ("load_bearing", "removable")


@cache
def _module_paths() -> tuple[pathlib.Path, ...]:
    """Every module the lifecycle detectors walk, resolved once per session."""
    return tuple(
        path
        for root in SCAN_ROOTS
        for path in sorted((REPO_ROOT / root).rglob("*.py"))
        if "__pycache__" not in path.parts
    )


def _group(relative: str) -> str:
    return "load_bearing" if "/src/" in f"/{relative}" else "removable"


@cache
def _measured() -> dict[str, int]:
    """All six ratchet rows in ONE walk: three detectors, six parametrized tests.

    Each test previously re-walked every module and re-ran every detector, so a
    six-row ratchet parsed and scanned the tree six times to answer six counts.
    """
    counts = {f"{kind}.{group}": 0 for kind in _DETECTORS for group in _GROUPS}
    for path in _module_paths():
        tree = canonical_tree(path)
        group = _group(relative_posix(path))
        for kind, detector in _DETECTORS.items():
            counts[f"{kind}.{group}"] += len(detector(tree, path))
    return counts


# Wider detection (receivers, import aliases, path doors) is the re-seed baseline; #2014 adds
# door cancel call sites by definition module (consumers counted, not condemned): 11/71.
_RATCHET = {
    "spawn.load_bearing": 10,
    "spawn.removable": 67,
    "retire.load_bearing": 11,
    "retire.removable": 71,
    "substitution.load_bearing": 0,
    # #1404: five blanket closer no-ops became recording, resource-releasing doubles.
    "substitution.removable": 1,
}


def _row_offenders(row: str) -> list[str]:
    kind, group = row.split(".")
    return [
        offender
        for path in _module_paths()
        if _group(relative_posix(path)) == group
        for offender in _DETECTORS[kind](canonical_tree(path), path)
    ]


@pytest.mark.parametrize("row", sorted(_RATCHET))
def test_lifecycle_sites_never_exceed_the_ratchet(row: str) -> None:
    found = _measured()[row]
    pinned = _RATCHET[row]
    assert found <= pinned, f"{row}: census {found} exceeds the pinned {pinned}:\n" + "\n  ".join(
        _row_offenders(row)
    )


@pytest.mark.parametrize("row", sorted(_RATCHET))
def test_the_ratchet_is_tight(row: str) -> None:
    found = _measured()[row]
    assert _RATCHET[row] <= found, f"{row}: ratchet {_RATCHET[row]} is stale; tree has {found}"


def test_the_gate_walks_every_derived_root() -> None:
    assert len(SCAN_ROOTS) >= 4
    assert len(_module_paths()) > 1000
    assert sum(_measured().values()) > 0


def _probe(source: str, path: pathlib.Path = PROBE_PATH) -> dict[str, list[str]]:
    tree = parsed_source(source, filename=str(path))
    return {kind: detector(tree, path) for kind, detector in _DETECTORS.items()}


def test_each_violation_class_bites_by_file_and_line() -> None:
    spawn = _probe("import asyncio\nasync def f():\n    asyncio.create_task(g())\n")
    assert spawn["spawn"] == ["tests/_lifecycle_probe.py:3 unmediated task spawn"]
    cancel = _probe("async def f(handler):\n    handler.cancel()\n")
    assert cancel["retire"] == ["tests/_lifecycle_probe.py:2 bare lifecycle cancel"]
    status = _probe("def f(job_store):\n    job_store.set_status('j', JobStatus.CANCELLED)\n")
    assert status["retire"] == ["tests/_lifecycle_probe.py:2 status-plane bypass"]
    substitute = _probe(
        "def test_x(monkeypatch):\n    monkeypatch.setattr(mod, 'shutdown_job_runner', _noop)\n"
    )
    assert substitute["substitution"] == ["tests/_lifecycle_probe.py:2 lifecycle seam substituted"]


def test_evasion_shapes_bite_by_file_and_line() -> None:
    subscript = _probe("async def f(tasks):\n    tasks[key].cancel()\n")
    assert subscript["retire"] == ["tests/_lifecycle_probe.py:2 bare lifecycle cancel"]
    alias = _probe("async def f():\n    t = get_handler()\n    t.cancel()\n")
    assert alias["retire"] == ["tests/_lifecycle_probe.py:3 bare lifecycle cancel"]
    imported = _probe("from asyncio import create_task as ct\ndef f():\n    ct(g())\n")
    assert imported["spawn"] == ["tests/_lifecycle_probe.py:3 unmediated task spawn"]
    lowercase = _probe("def f(store):\n    store.set_status('j', JobStatus.cancelled)\n")
    assert lowercase["retire"] == ["tests/_lifecycle_probe.py:2 status-plane bypass"]
    wf_sub = _probe("async def f(tasks):\n    await asyncio.wait_for(tasks[key])\n")
    assert wf_sub["retire"] == ["tests/_lifecycle_probe.py:2 wait_for as retirement"]
    wf_call = _probe("async def f():\n    await asyncio.wait_for(get_handler())\n")
    assert wf_call["retire"] == ["tests/_lifecycle_probe.py:2 wait_for as retirement"]


def test_door_exemption_is_by_relative_path_not_basename() -> None:
    source = "async def f():\n    asyncio.create_task(g())\n"
    decoy = REPO_ROOT / "tests" / "decoys" / "task_scope.py"
    assert _spawn_offenders(parsed_source(source, filename=str(decoy)), decoy) == [
        "tests/decoys/task_scope.py:2 unmediated task spawn"
    ]
    door = REPO_ROOT / "packages/crawlutron-admit/src/crawlutron_admit/task_scope.py"
    assert _spawn_offenders(parsed_source(source, filename=str(door)), door) == []


def _assert_door_test_admission(admitted_path: str) -> None:
    """Assert a door test file is admitted by exact relative path, not basename."""
    source = "async def f():\n    asyncio.create_task(g())\n"
    cancel_source = "async def f(handler):\n    handler.cancel()\n"
    basename = admitted_path.split("/")[-1]
    decoy = REPO_ROOT / "tests" / "decoys" / basename
    admitted = REPO_ROOT / admitted_path

    # Decoy with same basename must be flagged
    assert _spawn_offenders(parsed_source(source, filename=str(decoy)), decoy) == [
        f"tests/decoys/{basename}:2 unmediated task spawn"
    ]
    assert _retire_offenders(parsed_source(cancel_source, filename=str(decoy)), decoy) == [
        f"tests/decoys/{basename}:2 bare lifecycle cancel"
    ]

    # Admitted real path must be clean
    assert _spawn_offenders(parsed_source(source, filename=str(admitted)), admitted) == []
    assert _retire_offenders(parsed_source(cancel_source, filename=str(admitted)), admitted) == []


@pytest.mark.parametrize(
    "admitted_path",
    sorted(DOOR_TEST_FILES),
)
def test_door_test_admission_is_by_relative_path_not_basename(admitted_path: str) -> None:
    """Door test files are admitted by exact relative path; basename alone must not admit."""
    _assert_door_test_admission(admitted_path)


def test_framework_narrowings_and_the_door_do_not_fire() -> None:
    admitted = _probe(
        "async def f(scope):\n"
        "    async with TaskScope() as scope:\n"
        "        scope.spawn(make)\n"
        "        await scope.stop(handle)\n"
        "        asyncio.create_task(make())\n"
        "    timer.cancel()\n"
        "    future.cancel()\n"
        "    await response.aclose()\n"
    )
    assert not any(admitted.values())
    door = _probe("async def f():\n    asyncio.create_task(g())\n")
    door_tree = parsed_source("async def f():\n    asyncio.create_task(g())\n")
    door_path = REPO_ROOT / "packages/crawlutron-admit/src/crawlutron_admit/task_scope.py"
    assert _spawn_offenders(door_tree, door_path) == []
    assert door["spawn"]


def test_the_pooled_client_release_decoy_is_spared_for_its_receiver_name() -> None:
    """The sweep's quietness is evidence only if it sees real .cancel( sites; t.cancel() is one."""
    cancels = [
        node
        for path in _module_paths()
        for node in nodes_of(canonical_tree(path))
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "cancel"
    ]
    assert cancels, "the walk found no .cancel( site: the quietness below would be vacuous"
    groups = [_row_offenders(row) for row in ("retire.load_bearing", "retire.removable")]
    assert not [r for group in groups for r in group if "pooled_client" in r]


_DOOR_IMPORT = "from crawlutron.service import job_lifecycle\n\n\n"
#: A sibling of the door's own module: the caller package a relative import resolves against.
_DOOR_CALLER = REPO_ROOT / "packages/core/src/crawlutron/service/job_cores.py"
#: The door package's own __init__: a relative import there resolves against the package itself.
_DOOR_INIT_CALLER = REPO_ROOT / "packages/core/src/crawlutron/service/__init__.py"
#: A module in a different package, so the same relative spelling names no door.
_NON_DOOR_CALLER = REPO_ROOT / "packages/core/src/crawlutron/storage/job_store.py"
#: (expected, source, caller): RED is a door cancel consumer; QUIET is a read, a foreign def of
#: any receiver, a relative spelling that resolves outside the door, and a computed name.
_DOOR_MATRIX = (
    (True, _DOOR_IMPORT + "def f(job_id):\n    job_lifecycle.cancel_job_task(job_id)\n", PROBE_PATH),
    (
        True,
        "from crawlutron.service.job_runner import cancel_job_task\ndef f(j):\n    cancel_job_task(j)\n",
        PROBE_PATH,
    ),
    (True, _DOOR_IMPORT + "alias = job_lifecycle.cancel_all_tasks\n\n\ndef f():\n    alias()\n", PROBE_PATH),
    (True, _DOOR_IMPORT + "def f():\n    job_lifecycle.shutdown_job_runner()\n", PROBE_PATH),
    (
        True,
        _DOOR_IMPORT + 'def f(job_id):\n    getattr(job_lifecycle, "cancel_job_task")(job_id)\n',
        PROBE_PATH,
    ),
    (True, "from .job_lifecycle import cancel_job_task\ndef f(j):\n    cancel_job_task(j)\n", _DOOR_CALLER),
    (True, "from .job_lifecycle import cancel_job_task as cjt\ndef f(j):\n    cjt(j)\n", _DOOR_CALLER),
    (
        True,
        "from crawlutron.service.job_runner import cancel_job_task as cjt\ndef f(j):\n    cjt(j)\n",
        PROBE_PATH,
    ),
    (
        True,
        "from .job_lifecycle import cancel_job_task\ndef f(j):\n    cancel_job_task(j)\n",
        _DOOR_INIT_CALLER,
    ),
    (
        False,
        "from .job_lifecycle import cancel_job_task\ndef f(j):\n    cancel_job_task(j)\n",
        _NON_DOOR_CALLER,
    ),
    (False, "def f(bound, child):\n    bound.is_running()\n    child.is_running()\n", PROBE_PATH),
    (
        False,
        "class Loop:\n    def cancel_job_task(self, j): ...\ndef f(o, j):\n    o.cancel_job_task(j)\n",
        PROBE_PATH,
    ),
    (False, _DOOR_IMPORT + "def f(job_id, name):\n    getattr(job_lifecycle, name)(job_id)\n", PROBE_PATH),
)


@pytest.mark.parametrize(("expected", "source", "caller"), _DOOR_MATRIX)
def test_a_door_cancel_call_site_resolves_by_definition_module_not_name(
    expected: bool, source: str, caller: pathlib.Path
) -> None:
    rows = [row for row in _probe(source, caller)["retire"] if DOOR_CALL_MESSAGE in row]
    assert bool(rows) is expected, source


def test_an_aliased_reexport_is_keyed_by_its_local_name() -> None:
    """A re-exporter binding the door def under a door name exports it under that local name."""
    door_path = REPO_ROOT / LIFECYCLE_DOOR
    reexporter_path = REPO_ROOT / "packages/core/src/crawlutron/service/job_runner_alias_probe.py"
    reexporter = parsed_source(
        "from crawlutron.service.job_lifecycle import cancel_job_task as cancel_all_tasks\n",
        filename=str(reexporter_path),
    )
    modules = ((door_path, canonical_tree(door_path)), (reexporter_path, reexporter))
    tree = parsed_source(
        "from crawlutron.service.job_runner_alias_probe import cancel_all_tasks\n"
        "def f():\n    cancel_all_tasks()\n",
        filename=str(PROBE_PATH),
    )
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call))
    assert door_called(tree, call, PROBE_PATH, modules)


def test_a_relative_import_beyond_the_top_package_raises_not_quiet() -> None:
    """`from ...job_lifecycle import ...` inside the crawlutron package escapes the top level."""
    caller = REPO_ROOT / "packages/core/src/crawlutron/probe_module.py"
    source = "from ...job_lifecycle import cancel_job_task\ndef f(j):\n    cancel_job_task(j)\n"
    with pytest.raises(ValueError, match="beyond top-level"):
        _probe(source, caller)


def test_the_pooled_client_path_still_names_a_banned_receiver_cancel() -> None:
    """Quietness on the real `t.cancel()` is receiver-named: a task cancel there still fires."""
    path = REPO_ROOT / "packages/core/src/crawlutron/transport/pooled_client_release.py"
    fired = _probe("async def f(task):\n    task.cancel()\n", path)["retire"]
    assert fired == [
        "packages/core/src/crawlutron/transport/pooled_client_release.py:2 bare lifecycle cancel"
    ]
    spared = _probe("async def f(t):\n    t.cancel()\n", path)["retire"]
    assert spared == []


def test_retire_rows_append_door_rows_after_the_base_rows() -> None:
    """Door consumers append after bare rows even when the door call comes first in source."""
    source = (
        _DOOR_IMPORT
        + "def f(j):\n    job_lifecycle.cancel_job_task(j)\n\n\nasync def g(handler):\n    handler.cancel()\n"
    )
    assert _probe(source)["retire"] == [
        "tests/_lifecycle_probe.py:9 bare lifecycle cancel",
        "tests/_lifecycle_probe.py:5 " + DOOR_CALL_MESSAGE,
    ]


# The three real consumers a job_runner wrapper, a test shutdown and the door's own reset reach;
# lowering this list is a re-seed reviewed as a detector change, exactly like a ratchet move.
_DOOR_CONSUMERS = (
    "packages/core/src/crawlutron/service/job_cores.py:180 " + DOOR_CALL_MESSAGE,
    "packages/core/src/crawlutron/service/job_runner.py:365 " + DOOR_CALL_MESSAGE,
    "packages/core/src/crawlutron/service/job_runner.py:469 " + DOOR_CALL_MESSAGE,
)


def test_the_load_bearing_tree_pins_three_door_consumers_by_file_and_line() -> None:
    """Three real call sites consume the door; each census row names its file and line."""
    rows = [row for row in _row_offenders("retire.load_bearing") if DOOR_CALL_MESSAGE in row]
    assert rows == list(_DOOR_CONSUMERS)


def test_the_door_itself_and_an_admitted_probe_report_no_door_rows() -> None:
    """A door is the surface, so counting it would be the door counting itself."""
    for relative in (LIFECYCLE_DOOR, "tests/service/test_resume_wedge_liveness.py"):
        path = REPO_ROOT / relative
        rows = [row for row in _retire_offenders(canonical_tree(path), path) if DOOR_CALL_MESSAGE in row]
        assert rows == []


def test_a_same_named_foreign_definition_reports_no_door_rows() -> None:
    """A local ``cancel_job_task`` defined in a decoy module is not the door's."""
    foreign = "def cancel_job_task(j):\n    return None\n\n\ndef retire(j):\n    cancel_job_task(j)\n"
    decoy = REPO_ROOT / "tests" / "decoys" / "foreign_lifecycle.py"
    assert _retire_offenders(parsed_source(foreign, filename=str(decoy)), decoy) == []


def test_a_duplicate_door_definition_raises_instead_of_going_quiet() -> None:
    """Two members defining one module name must raise: len(origin) == 1 is the rule, not a skip."""
    paths = (
        REPO_ROOT / "packages/core/src/crawlutron/service/duplicate_probe.py",
        REPO_ROOT / "packages/sdk/src/crawlutron/service/duplicate_probe.py",
    )
    source = "def cancel_job_task(j):\n    return None\n"
    modules = [(path, parsed_source(source, filename=str(path))) for path in paths]
    index = _module_definition_index(modules)
    assert len(index["crawlutron.service.duplicate_probe.cancel_job_task"]) == 2
    with pytest.raises(AssertionError, match="ambiguous definition"):
        is_door_origin(index, "crawlutron.service.duplicate_probe.cancel_job_task")
