"""Bare ``json.loads`` is an unmediated parse edge; all app-tree occurrences route
through :func:`crawlutron.safety.json_safe.parse_json`.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests._walk_primitives import parsed_source
from tests._walk_resolution import resolved_call_name
from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import app_python_files, call_nodes, offender_at
from tests.invariants._shared import assert_ratchet_within

_PROBE_PATH = REPO_ROOT / "tests" / "_json_loads_probe.py"

#: Exempt door modules by exact relative path, never basename.
#: Extract is scanned too (see _module_paths); json_door.py is its sole door.
_DOOR_PATHS = frozenset(
    {
        "packages/core/src/crawlutron/safety/json_safe.py",
        "packages/extract/src/crawlutron_extract/json_door.py",
    }
)


def _json_loads_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    relative = relative_posix(path)
    if relative in _DOOR_PATHS:
        return []
    return [
        offender_at(path, node, "bare json.loads outside the parse_json door")
        for node in call_nodes(tree)
        if resolved_call_name(tree, node) == "json.loads"
    ]


_DETECTORS = {"json_loads": _json_loads_offenders}
_GROUPS = ("load_bearing",)


def _module_paths() -> tuple[pathlib.Path, ...]:
    # APP_ROOTS already includes extract (its json_door.py is the sole exempted door).
    return app_python_files()


def _group(relative: str) -> str:
    return "load_bearing"


def _measured() -> dict[str, int]:
    counts: dict[str, int] = {}
    for kind in _DETECTORS:
        for group in _GROUPS:
            counts[f"{kind}.{group}"] = 0
    from tests._walk_primitives import _streamed_trees

    for path, tree in _streamed_trees(_module_paths()):
        for kind, detector in _DETECTORS.items():
            counts[f"{kind}.load_bearing"] += len(detector(tree, path))
    return counts


# Detector-correction re-seed: down-only. The four left are frozen migrations 0003/0006 and
# the cache/cookie decoders that classify non-finite corruption before any ledger decision.
_RATCHET = {
    "json_loads.load_bearing": 4,
}


def _row_offenders(row: str) -> list[str]:
    from tests._walk_primitives import _streamed_trees

    kind, group = row.split(".")
    detector = _DETECTORS[kind]
    return [
        offender
        for path, tree in _streamed_trees(_module_paths())
        if _group(relative_posix(path)) == group
        for offender in detector(tree, path)
    ]


@pytest.mark.parametrize("row", sorted(_RATCHET))
def test_json_loads_sites_never_exceed_the_ratchet(row: str) -> None:
    assert_ratchet_within(row, _measured(), _RATCHET, _row_offenders, subject="bare json.loads sites")


@pytest.mark.parametrize("row", sorted(_RATCHET))
def test_the_json_loads_ratchet_is_tight(row: str) -> None:
    found = _measured()[row]
    assert _RATCHET[row] <= found, f"{row}: ratchet {_RATCHET[row]} is stale; tree has {found}"


def test_the_gate_walks_every_app_tree() -> None:
    paths = app_python_files()
    assert len(paths) > 100
    assert sum(_measured().values()) > 0


def _probe(source: str) -> dict[str, list[str]]:
    tree = parsed_source(source, filename=str(_PROBE_PATH))
    return {kind: detector(tree, _PROBE_PATH) for kind, detector in _DETECTORS.items()}


def test_each_violation_class_bites_by_file_and_line() -> None:
    found = _probe("import json\ndef f():\n    data = json.loads('{}')\n")
    assert found["json_loads"] == ["tests/_json_loads_probe.py:3 bare json.loads outside the parse_json door"]


def test_door_exemption_is_by_relative_path_not_basename() -> None:
    source = "import json\ndef f():\n    data = json.loads('{}')\n"
    decoy = REPO_ROOT / "tests" / "decoys" / "json_safe.py"
    assert _json_loads_offenders(parsed_source(source, filename=str(decoy)), decoy) == [
        "tests/decoys/json_safe.py:3 bare json.loads outside the parse_json door"
    ]
    door = REPO_ROOT / "packages/core/src/crawlutron/safety/json_safe.py"
    assert _json_loads_offenders(parsed_source(source, filename=str(door)), door) == []


def test_extract_json_door_exempted_by_exact_path():
    source = "import json\ndef f():\n    data = json.loads('{}')\n"
    door = REPO_ROOT / "packages/extract/src/crawlutron_extract/json_door.py"
    assert _json_loads_offenders(parsed_source(source, filename=str(door)), door) == []


def test_json_scan_streams_unique_paths_without_retaining_ast_caches() -> None:
    """Unique source paths (#784 added seven receipt modules, #2218 added five lease/outbox modules,
    #2408 split added three extract modules) and empty caches after scan."""
    from tests.invariants._cache_walk_probe import assert_scan_leaves_no_walk_caches

    paths = _module_paths()
    assert len(paths) == 589 and len(set(paths)) == 589, "duplicate extract walk survived"
    assert REPO_ROOT / "packages/extract/src/crawlutron_extract/json_door.py" in paths
    counts = assert_scan_leaves_no_walk_caches(_measured)
    assert counts == {"json_loads.load_bearing": 4}
