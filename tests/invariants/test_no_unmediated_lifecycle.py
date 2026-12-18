"""The lifecycle census pins raw spawn/stop sites and every consumer of the lifecycle door.

The doors admit the operations; this gate counts who else reaches them, by file and line. A
widening is a re-seed reviewed as a detector change, never a quiet bump.
"""

from __future__ import annotations

import ast

import pytest

from tests._walk_primitives import SCAN_ROOTS
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import canonical_tree, nodes_of, parsed_source
from tests.invariants._cache_walk_probe import assert_scan_leaves_no_walk_caches
from tests.invariants._lifecycle_census import (
    _measured,
    _module_paths,
    _probe,
    _retire_offenders,
    _row_offenders,
    _spawn_offenders,
)
from tests.invariants._lifecycle_door import DOOR_TEST_FILES

# Wider detection (receivers, aliases, path doors) is the re-seed baseline; #2014 door cancels,
# #1492 six consumers, #2258 delete/teardown retire, #2361 drain, #2404 cffi close owner.
_RATCHET = {
    "spawn.load_bearing": 9,
    "spawn.removable": 67,
    "retire.load_bearing": 12,
    "retire.removable": 73,
    "substitution.load_bearing": 0,
    # #1404: five blanket closer no-ops became recording, resource-releasing doubles.
    "substitution.removable": 1,
}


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


def test_replacement_shapes_and_class_scope_admission_bite() -> None:
    """Kills the class-scope, constant-noop and non-noop fall-through mutants."""
    scoped = _probe("class TaskScope:\n    def start(self):\n        asyncio.create_task(make())\n")
    assert scoped["spawn"] == []
    constant = _probe("def test_x(monkeypatch):\n    monkeypatch.setattr(mod, 'shutdown', None)\n")
    assert constant["substitution"] == ["tests/_lifecycle_probe.py:2 lifecycle seam substituted"]
    attribute = _probe(
        "def test_x(monkeypatch, obj):\n    monkeypatch.setattr(mod, 'shutdown', obj.handler)\n"
    )
    assert attribute["substitution"] == []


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


def test_lifecycle_scan_streams_without_retaining_ast_caches() -> None:
    """Exact census counts with empty caches; kills M10, M12, M13, M14 and M15."""
    counts = assert_scan_leaves_no_walk_caches(_measured)
    assert counts == {
        "spawn.load_bearing": 10,
        "spawn.removable": 67,
        "retire.load_bearing": 12,
        "retire.removable": 73,
        "substitution.load_bearing": 0,
        "substitution.removable": 1,
    }
