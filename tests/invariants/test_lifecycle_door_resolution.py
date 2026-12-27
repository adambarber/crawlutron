"""Door call-site resolution: a lifecycle-door consumer is found by definition module, not by name.

The census and the ratchet live in ``test_no_unmediated_lifecycle``; this module pins the resolution
shapes -- absolute, aliased, relative, nested, and the shapes that must stay quiet.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import canonical_tree, parsed_source
from tests.invariants._lifecycle_census import (
    _probe,
    _retire_offenders,
    _row_offenders,
)
from tests.invariants._lifecycle_door import (
    DOOR_CALL_MESSAGE,
    LIFECYCLE_DOOR,
    PROBE_PATH,
    door_called,
    is_door_origin,
)
from tests.invariants._shared import _module_definition_index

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
    (True, "from . import job_lifecycle\ndef f(j):\n    job_lifecycle.cancel_job_task(j)\n", _DOOR_CALLER),
    (True, "from . import job_lifecycle as jl\ndef f(j):\n    jl.cancel_job_task(j)\n", _DOOR_CALLER),
    (
        True,
        "def f(j):\n    from .job_lifecycle import cancel_job_task\n    cancel_job_task(j)\n",
        _DOOR_CALLER,
    ),
    (
        False,
        "from . import job_lifecycle\ndef f(j):\n    job_lifecycle.cancel_job_task(j)\n",
        _NON_DOOR_CALLER,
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


# The three real consumers: a delete core, the runner's own reset and cancel. Anchoring on
# the enclosing function keeps the pin stable when lines move inside it.
_DOOR_CONSUMERS = (
    ("packages/core/src/crawlutron/service/job_controls.py", "cancel_job"),
    ("packages/core/src/crawlutron/service/job_cores.py", "delete_job_core"),
    ("packages/core/src/crawlutron/service/job_runner.py", "reset_job_runner"),
)


def _enclosing_function(path: pathlib.Path, line: int) -> str:
    """The innermost function around ``line``: a stable anchor for a door call site."""
    hits = [
        (node.lineno, node.name)
        for node in ast.walk(canonical_tree(path))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.lineno <= line <= (node.end_lineno or node.lineno)
    ]
    return max(hits)[1] if hits else ""


def test_the_load_bearing_tree_pins_three_door_consumers_by_file_and_function() -> None:
    """Three real call sites consume the door; each census row anchors to its function."""
    rows = [row for row in _row_offenders("retire.load_bearing") if DOOR_CALL_MESSAGE in row]
    anchored = []
    for row in rows:
        path_text, _, rest = row.partition(":")
        anchored.append((path_text, _enclosing_function(REPO_ROOT / path_text, int(rest.split(" ", 1)[0]))))
    assert anchored == list(_DOOR_CONSUMERS)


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


@pytest.mark.parametrize("row", [object(), (), ("not-a-path",)])
def test_malformed_door_origin_row_raises_type_error(row: object) -> None:
    """Kills M52: malformed origin rows are refused, never silently read as paths."""
    with pytest.raises(TypeError, match="door origin row carries no path"):
        is_door_origin(
            {"crawlutron.service.probe.cancel_job_task": [row]}, "crawlutron.service.probe.cancel_job_task"
        )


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
