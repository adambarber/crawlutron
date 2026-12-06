"""Unmediated task/connection lifecycle operations are a banned alternate surface.

Only the TaskScope door admits spawn/stop; alternates are ratcheted, narrowings named here.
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
    single_target_name_assignments,
)
from tests.invariants._shared import DefinitionNode, _module_definition_index, _module_name

_SPAWN_LEAVES = frozenset({"create_task", "ensure_future"})
_DOOR_PATHS = frozenset(
    {
        "packages/crawlutron-admit/src/crawlutron_admit/task_scope.py",
        "packages/core/src/crawlutron/service/job_lifecycle.py",
    }
)
# Door conformance suites construct raw tasks to prove their doors' lifecycle behavior.
# The liveness probes here cancel the same doors' retire paths directly.
_DOOR_TEST_FILES = frozenset(
    {
        "tests/admission/test_task_scope.py",
        "tests/admission/test_task_scope_idempotent_release.py",
        "tests/admission/test_task_scope_exit_bound.py",
        "tests/api/test_async_crawl_cancel_double_landing.py",
        "tests/api/test_async_crawl_cancel_while_queued.py",
        "tests/service/test_resume_wedge_liveness.py",
        "tests/transport/test_browser_pool_cancel_acquire.py",
        "tests/transport/test_pooled_release_reset.py",
        "tests/transport/test_release_page_cancel.py",
        "tests/transport/test_browser_release_cancel.py",
    }
)
_BAN_RECEIVERS = ("task", "runner", "handler", "probe", "fetch", "forward", "closing_task")
_NARROW_RECEIVERS = ("timer", "future", "concurrent_future")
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

_PROBE_PATH = REPO_ROOT / "tests" / "_lifecycle_probe.py"


def _leaf(call: ast.Call) -> str:
    func = call.func
    return getattr(func, "id", None) or getattr(func, "attr", None) or ""


def _call_name(tree: ast.Module, call: ast.Call) -> str:
    return resolved_call_name(tree, call)


#: The lifecycle door's own module: a call it defines is the mediated retire surface.
_LIFECYCLE_DOOR = next(path for path in _DOOR_PATHS if path.endswith("/job_lifecycle.py"))
# The narrow claim is the retire plane: is_running/tracked_task are reads (a caller reading
# liveness is not bypassing anything) and the spawn pair belongs to the spawn rows.
_DOOR_CANCEL_DEFS = frozenset({"cancel_all_tasks", "cancel_job_task", "shutdown_job_runner"})
type _DoorIndex = dict[str, list[tuple[pathlib.Path, ast.Module, DefinitionNode]]]


@cache
def _door_call_index() -> tuple[_DoorIndex, dict[str, str]]:
    """Definition index plus every one-hop re-export of a door cancel/shutdown.

    One hop only: a re-export of a re-export is a stated hole (no live call site), and a
    relative ``from .job_lifecycle import`` is a stated hole (zero live ones, derived).
    """
    modules = tuple((path, canonical_tree(path)) for path in _module_paths())
    index = _module_definition_index(modules)
    exports: dict[str, str] = {}
    for path, tree in modules:
        for node in tree.body:
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            for alias in node.names:
                origin = index.get(f"{node.module}.{alias.name}", [])
                if len(origin) == 1 and relative_posix(origin[0][0]) == _LIFECYCLE_DOOR:
                    exports[f"{_module_name(path)}.{alias.asname or alias.name}"] = _LIFECYCLE_DOOR
    return index, exports


def _door_called(tree: ast.Module, call: ast.Call) -> bool:
    """Is ``call`` a door cancel/shutdown reached by definition, not by its name?

    Resolution is the callee's definition module, so a same-named foreign function is
    quiet and a door function reached through a one-hop re-export still reds.
    """
    if _resolved_leaf(tree, call) not in _DOOR_CANCEL_DEFS:
        return False
    name = _call_name(tree, call)
    index, exports = _door_call_index()
    if exports.get(name) == _LIFECYCLE_DOOR:
        return True
    origin = index.get(name, [])
    return len(origin) == 1 and relative_posix(origin[0][0]) == _LIFECYCLE_DOOR


def _resolved_leaf(tree: ast.Module, call: ast.Call) -> str:
    return _call_name(tree, call).rsplit(".", 1)[-1]


def _alias_names(tree: ast.Module) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node, name in single_target_name_assignments(nodes_of(tree), lambda _: True):
        resolved = resolved_expr_name(tree, node.value).lower()
        if resolved:
            aliases[name] = resolved
    return aliases


def _base_expr(expr: ast.expr) -> ast.expr:
    if isinstance(expr, ast.Subscript):
        return _base_expr(expr.value)
    return expr


def _banned_expr(tree: ast.Module, expr: ast.expr, aliases: dict[str, str]) -> bool:
    base = _base_expr(expr)
    if isinstance(base, ast.Call):
        return _banned_receiver(_call_name(tree, base).rsplit(".", 1)[-1].lower())
    if _banned_receiver(resolved_expr_name(tree, base).lower()):
        return True
    alias = aliases.get(base.id) if isinstance(base, ast.Name) else None
    return bool(alias and _banned_receiver(alias))


def _is_door_file(relative: str) -> bool:
    return relative in _DOOR_PATHS


def _banned_receiver(name: str) -> bool:
    return any(token in name for token in _BAN_RECEIVERS) and not any(
        token in name for token in _NARROW_RECEIVERS
    )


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
    if _is_door_file(relative) or relative in _DOOR_TEST_FILES:
        return []
    parents = parent_map(tree)
    return [
        offender_at(path, node, "unmediated task spawn")
        for node in nodes_of(tree)
        if isinstance(node, ast.Call)
        and _resolved_leaf(tree, node) in _SPAWN_LEAVES
        and not _in_admitted(tree, node, parents)
    ]


def _status_bypass(node: ast.Call) -> bool:
    if _leaf(node) != "set_status":
        return False
    values = [*node.args, *(keyword.value for keyword in node.keywords)]
    return any("CANCELLED" in ast.unparse(value).upper() for value in values)


def _wait_for_retirement(tree: ast.Module, node: ast.Call, aliases: dict[str, str]) -> bool:
    if _leaf(node) != "wait_for" or not node.args:
        return False
    return _banned_expr(tree, node.args[0], aliases)


def _retire_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    relative = relative_posix(path)
    if _is_door_file(relative) or relative in _DOOR_TEST_FILES:
        return []
    aliases = _alias_names(tree)
    offenders: list[str] = []
    for node in nodes_of(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "cancel"
            and _banned_expr(tree, func.value, aliases)
        ):
            offenders.append(offender_at(path, node, "bare lifecycle cancel"))
        elif "job_store" not in relative and _status_bypass(node):
            offenders.append(offender_at(path, node, "status-plane bypass"))
        elif _wait_for_retirement(tree, node, aliases):
            offenders.append(offender_at(path, node, "wait_for as retirement"))
        elif _door_called(tree, node):
            offenders.append(offender_at(path, node, "lifecycle door cancel bypass"))
    return offenders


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
# door cancel/shutdown calls by definition module: 11 = +3 producers, 71 = +17 test callers.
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
    assert found <= _RATCHET[row], f"{row}: {found} alternate sites exceed {_RATCHET[row]}:\n" + "\n  ".join(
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


def _probe(source: str) -> dict[str, list[str]]:
    tree = parsed_source(source, filename=str(_PROBE_PATH))
    return {kind: detector(tree, _PROBE_PATH) for kind, detector in _DETECTORS.items()}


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
    sorted(_DOOR_TEST_FILES),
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


_DOOR_IMPORT = "from crawlutron.service import job_lifecycle\n\n\n"
#: (expected, source): RED is a door cancel; QUIET is a read, a foreign def, a double, a stated hole.
_DOOR_MATRIX = (
    (True, _DOOR_IMPORT + "def f(job_id):\n    job_lifecycle.cancel_job_task(job_id)\n"),
    (True, "from crawlutron.service.job_runner import cancel_job_task\ndef f(j):\n    cancel_job_task(j)\n"),
    (True, _DOOR_IMPORT + "alias = job_lifecycle.cancel_all_tasks\n\n\ndef f():\n    alias()\n"),
    (True, _DOOR_IMPORT + "def f():\n    job_lifecycle.shutdown_job_runner()\n"),
    (True, _DOOR_IMPORT + 'def f(job_id):\n    getattr(job_lifecycle, "cancel_job_task")(job_id)\n'),
    (False, "def f(bound, child):\n    bound.is_running()\n    child.is_running()\n"),
    (False, "class Loop:\n    def cancel_job_task(self, j): ...\ndef f(o, j):\n    o.cancel_job_task(j)\n"),
    (False, "from .job_lifecycle import cancel_job_task\ndef f(j):\n    cancel_job_task(j)\n"),
    (False, _DOOR_IMPORT + "def f(job_id, name):\n    getattr(job_lifecycle, name)(job_id)\n"),
)


@pytest.mark.parametrize(("expected", "source"), _DOOR_MATRIX)
def test_a_door_cancel_reds_by_definition_module_and_its_decoys_stay_quiet(
    expected: bool, source: str
) -> None:
    assert bool([row for row in _probe(source)["retire"] if "door cancel" in row]) is expected, source


def test_the_measured_rows_name_the_door_consumers_and_spare_door_and_decoy() -> None:
    """The real tree pins 3 door consumers by file and line; a same-named foreign def is quiet."""
    assert [row for row in _row_offenders("retire.load_bearing") if "door cancel" in row] == [
        "packages/core/src/crawlutron/service/job_cores.py:180 lifecycle door cancel bypass",
        "packages/core/src/crawlutron/service/job_runner.py:365 lifecycle door cancel bypass",
        "packages/core/src/crawlutron/service/job_runner.py:469 lifecycle door cancel bypass",
    ]
    for relative in (_LIFECYCLE_DOOR, "tests/service/test_resume_wedge_liveness.py"):
        path = REPO_ROOT / relative
        assert [row for row in _retire_offenders(canonical_tree(path), path) if "door cancel" in row] == []
    rows = [_row_offenders(row) for row in ("retire.load_bearing", "retire.removable")]
    assert not [r for group in rows for r in group if "gate_fanout" in r or "pooled_client" in r]
    foreign = "def cancel_job_task(j):\n    return None\n\n\ndef retire(j):\n    cancel_job_task(j)\n"
    decoy = REPO_ROOT / "tests" / "decoys" / "foreign_lifecycle.py"
    assert _retire_offenders(parsed_source(foreign, filename=str(decoy)), decoy) == []
    probe_rows = [row for row in _probe(_DOOR_MATRIX[0][1])["retire"] if "door cancel" in row]
    assert probe_rows == ["tests/_lifecycle_probe.py:5 lifecycle door cancel bypass"]
