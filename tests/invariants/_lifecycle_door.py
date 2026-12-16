"""The lifecycle door plane: which paths are doors, and who consumes their cancel/shutdown.

A call is a door consumer when the module DEFINING its callee is the door -- never because a
same-named function merely appears, and a relative import resolves through the caller's package.
"""

from __future__ import annotations

import ast
import pathlib
from functools import cache

from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import canonical_tree, nodes_of, offender_at, resolved_call_name
from tests.invariants._shared import DefinitionNode, _module_definition_index, _module_name

#: The synthetic filename every lifecycle probe parses as: one path, both test modules.
PROBE_PATH = REPO_ROOT / "tests" / "_lifecycle_probe.py"

DOOR_PATHS = frozenset(
    {
        "packages/crawlutron-admit/src/crawlutron_admit/task_scope.py",
        "packages/core/src/crawlutron/service/job_lifecycle.py",
    }
)
#: The lifecycle door's own module: a call it defines is the mediated retire surface.
LIFECYCLE_DOOR = next(path for path in DOOR_PATHS if path.endswith("/job_lifecycle.py"))
# The narrow claim is the retire plane: is_running/tracked_task are reads (a caller reading
# liveness is not bypassing anything) and the spawn pair belongs to the spawn rows.
DOOR_CANCEL_DEFS = frozenset({"cancel_all_tasks", "cancel_job_task", "shutdown_job_runner"})
#: The census row a door consumer earns: a mediated call site, not a bypass.
DOOR_CALL_MESSAGE = "lifecycle door cancel call site"
# Door conformance suites construct raw tasks to prove their doors' lifecycle behavior.
# The liveness probes here cancel the same doors' retire paths directly.
DOOR_TEST_FILES = frozenset(
    {
        "tests/admission/_task_scope_harness.py",
        "tests/admission/test_task_scope.py",
        "tests/admission/test_task_scope_idempotent_release.py",
        "tests/admission/test_task_scope_exit_bound.py",
        "tests/api/test_async_crawl_cancel_double_landing.py",
        # #2258: the async door's admit window is held open by raw tasks, by construction.
        "tests/api/test_admission_counts_once.py",
        "tests/api/test_async_crawl_cancel_while_queued.py",
        "tests/service/test_job_runner_shutdown_grace.py",  # #1673 shutdown drain conformance
        "tests/service/test_resume_wedge_liveness.py",
        "tests/transport/test_browser_pool_cancel_acquire.py",
        "tests/transport/test_pooled_release_reset.py",
        "tests/transport/test_release_page_cancel.py",
        "tests/transport/test_browser_release_cancel.py",
    }
)
type DoorIndex = dict[str, list[tuple[pathlib.Path, ast.Module, DefinitionNode]]]
#: The parsed modules one census indexes, as :func:`door_modules` builds them.
type DoorModules = tuple[tuple[pathlib.Path, ast.Module], ...]


def is_door_file(relative: str) -> bool:
    return relative in DOOR_PATHS


@cache
def door_modules(paths: tuple[pathlib.Path, ...]) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """Parse every walked module once per path tuple; the census indexes this tuple."""
    return tuple((path, canonical_tree(path)) for path in paths)


def is_door_origin(index: DoorIndex, name: str) -> bool:
    """Is ``name`` defined exactly once, in the door? Two definitions raise, never excuse."""
    origin = index.get(name, [])
    assert len(origin) <= 1, f"ambiguous definition {name}: {[str(path) for path, *_rest in origin]}"
    return bool(origin) and relative_posix(origin[0][0]) == LIFECYCLE_DOOR


def _package_of(path: pathlib.Path) -> str:
    module = _module_name(path)
    return module if path.name == "__init__.py" else module.rsplit(".", 1)[0]


def _imported_module(node: ast.ImportFrom, path: pathlib.Path) -> str:
    """The absolute module a from-import names, resolving ``node.level`` against ``path``."""
    module = node.module or ""
    if not node.level:
        return module
    parts = _package_of(path).split(".")
    if node.level - 1 >= len(parts):
        raise ValueError(f"relative import beyond top-level package in {path}: level {node.level}")
    base = parts[: len(parts) - (node.level - 1)]
    return ".".join([*base, module]) if base and module else ".".join(base)


def _module_from_imports(tree: ast.Module, path: pathlib.Path):
    """Yield ``(absolute, prefix, imported_name, local_name)`` for this tree's from-imports.

    Every node counts, not only ``tree.body``: a door imported inside a function still
    binds there. A dotted ``prefix`` equal to ``absolute`` means an absolute import.
    """
    for node in nodes_of(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        absolute = _imported_module(node, path)
        prefix = node.module or ""
        for alias in node.names:
            yield absolute, prefix, alias.name, alias.asname or alias.name


def _door_defs_in(index: DoorIndex, module: str) -> list[str]:
    """The door cancel/shutdown definitions that ``module`` defines, per the index."""
    return sorted(name for name in DOOR_CANCEL_DEFS if is_door_origin(index, f"{module}.{name}"))


@cache
def door_exports(modules: DoorModules) -> tuple[DoorIndex, dict[str, str]]:
    """Definition index plus every one-hop re-export of a door cancel/shutdown.

    One hop only: a re-export of a re-export is a stated hole (no live call site).
    """
    index = _module_definition_index(modules)
    exports: dict[str, str] = {}
    for path, tree in modules:
        for absolute, _prefix, imported, local in _module_from_imports(tree, path):
            if imported in DOOR_CANCEL_DEFS and is_door_origin(index, f"{absolute}.{imported}"):
                exports[f"{_module_name(path)}.{local}"] = LIFECYCLE_DOOR
    return index, exports


def _relative_spellings(tree: ast.Module, path: pathlib.Path, index: DoorIndex) -> set[str]:
    """The call spellings this tree's relative imports give to a door cancel/shutdown.

    A symbol import spells ``module.def``; a submodule import (``from . import
    job_lifecycle``) spells ``local.def``, which no definition index key covers.
    """
    spellings: set[str] = set()
    for absolute, prefix, imported, local in _module_from_imports(tree, path):
        if prefix == absolute:
            continue
        if imported in DOOR_CANCEL_DEFS and is_door_origin(index, f"{absolute}.{imported}"):
            spellings.add(f"{prefix}.{imported}")
        spellings.update(f"{local}.{name}" for name in _door_defs_in(index, f"{absolute}.{imported}"))
    return spellings


def door_called(tree: ast.Module, call: ast.Call, path: pathlib.Path, modules: DoorModules) -> bool:
    """Is ``call`` a door cancel/shutdown reached by definition, not by its name?

    Resolution is the definition module, never the spelling: a foreign same-named def is quiet,
    a one-hop re-export still reds, and a relative import resolves through ``path``'s package.
    """
    name = resolved_call_name(tree, call)
    if name.rsplit(".", 1)[-1] not in DOOR_CANCEL_DEFS:
        return False
    index, exports = door_exports(modules)
    if exports.get(name) == LIFECYCLE_DOOR or is_door_origin(index, name):
        return True
    return name in _relative_spellings(tree, path, index)


def door_rows(tree: ast.Module, path: pathlib.Path, modules: DoorModules) -> list[str]:
    """Every door cancel/shutdown call site in one module, in node order.

    The door's own module and its admitted conformance probes report none: they ARE the
    surface, so a row there would be the door counting itself.
    """
    relative = relative_posix(path)
    if is_door_file(relative) or relative in DOOR_TEST_FILES:
        return []
    return [
        offender_at(path, node, DOOR_CALL_MESSAGE)
        for node in nodes_of(tree)
        if isinstance(node, ast.Call) and door_called(tree, node, path, modules)
    ]
