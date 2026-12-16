"""The raw-open ratchet: every file door counts unless admitted by (file, function)."""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import (
    call_nodes,
    enclosing_function,
    offender_at,
    parent_map,
    parsed_source,
)
from tests.invariants._path_sweep import sweep

#: Raw file-DOOR forms: a bare ``open``/``fdopen`` and ``<expr>.open``. Reads only; the
#: write family (``write_text``/``write_bytes``) is a separate ratchet, not this ceiling.
_OPEN_ATTRS = frozenset({"open", "fdopen"})

#: Admitted raw ``open`` sites, by (file, function), never a whole file. A scripts-local
#: read door cannot import tests.* (#2010); the battery lock needs an fd for flock.
_OPEN_DOORS = frozenset(
    {
        ("scripts/dependency_audit.py", "read_text"),
        ("scripts/battery_lock.py", "_open_slot"),
        ("scripts/walk_primitives.py", "read_head_text"),
        ("packages/core/src/crawlutron/config/file_read.py", "read_bytes"),
    }
)

#: The only file this ratchet skips is the gate itself; a DOOR's raw opens must be visible.
_OPEN_DETECTOR_ONLY = frozenset({"tests/invariants/test_path_open_chokepoint.py"})


def _raw_open(node: ast.AST) -> bool:
    """True for ``open(...)`` and ``<expr>.open(...)``: both bypass the read-text door."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in _OPEN_ATTRS
    return isinstance(func, ast.Attribute) and func.attr in _OPEN_ATTRS


def _open_nodes(tree: ast.Module) -> list[ast.Call]:
    """Every raw ``open`` call in ``tree``."""
    return [node for node in call_nodes(tree) if _raw_open(node)]


def _admitted_open_ids(tree: ast.Module, relative: str) -> frozenset[int]:
    """The door functions' own calls, by node id: a (file, function) admission, not a file."""
    parents = parent_map(tree)
    return frozenset(
        id(node)
        for node in _open_nodes(tree)
        if (owner := enclosing_function(node, parents)) is not None and (relative, owner.name) in _OPEN_DOORS
    )


def _open_sites(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Name every raw ``open`` outside the admitted (file, function) door, by file:line."""
    relative = path.relative_to(REPO_ROOT).as_posix()
    admitted = _admitted_open_ids(tree, relative)
    return [
        offender_at(path, node, "raw open(...) must go through a sanctioned read door")
        for node in _open_nodes(tree)
        if id(node) not in admitted
    ]


#: Raw ``open`` ceiling, pinned AT the measured count with the door admitted: never raised.
#: ``open``/``fdopen`` are door forms ``_FS_ATTRS`` cannot see, so they carry their own (#1994).
_OPEN_CEILING = 31


def _open_sweep() -> list[str]:
    """Open-ratchet sweep: every root but this gate, so a door's raw opens still count."""
    return sweep(_open_sites, door_test=lambda relative: relative in _OPEN_DETECTOR_ONLY)


def test_raw_open_sites_never_grow() -> None:
    """Ceiling on raw ``open`` sites, the one scripts read door admitted by name.

    Equality both ways: a rise adds an offender, a fall means lower the pin.
    """
    found = _open_sweep()
    assert len(found) == _OPEN_CEILING, (
        f"raw open sites: measured {len(found)}, pinned {_OPEN_CEILING}; "
        f"a rise is a new offender, a fall must lower the pin: {found[:8]}"
    )


@pytest.mark.parametrize(("door", "function"), sorted(_OPEN_DOORS))
def test_each_open_door_admits_one_file_and_one_function(door: str, function: str) -> None:
    """The admission is path-exact AND function-exact: a decoy in either place must red."""
    door_path = REPO_ROOT / door
    elsewhere = parsed_source(f"def {function}(path):\n    return path.open()\n", "probe.py")
    assert _open_sites(elsewhere, REPO_ROOT / "scripts/probe.py"), "same name in another file passed"
    assert not _open_sites(elsewhere, door_path), "the door function itself must be admitted"
    sibling = parsed_source("def other(path):\n    return path.open()\n", "probe.py")
    assert _open_sites(sibling, door_path), "a sibling function inside the door file passed"


def test_the_open_ratchet_sees_inside_a_door_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """A door module is not exempt: `utils/paths.py` holds three raw opens today.

    The sweep skips only this gate, so a planted row there must be counted (31 -> 32).
    """
    planted = REPO_ROOT / "utils" / "paths.py"
    probe = parsed_source("def project(path):\n    return path.open('rb')\n")
    rows = iter(((planted, probe),))
    monkeypatch.setattr(
        "tests.invariants._path_sweep.trees_under",
        lambda root: rows if root == planted.parent else iter(()),
    )
    found = _open_sweep()
    assert [row.split(" ")[0] for row in found] == ["utils/paths.py:2"], found
