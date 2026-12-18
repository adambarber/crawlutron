"""The lifecycle door plane: which paths are doors, and who consumes their cancel/shutdown.

A call is a door consumer when the module DEFINING its callee is the door -- never because a
same-named function merely appears, and a relative import resolves through the caller's package.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterable, Mapping, Sequence
from functools import cache

from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import canonical_tree, nodes_of, offender, offender_at, resolved_call_name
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
#: Either full definition rows or streamed path-only rows.
type DoorIndexView = Mapping[str, Sequence[object]]
#: Tree-free door facts: qualified origin paths and the re-export map.
type DoorFacts = tuple[DoorIndexView, dict[str, str]]
#: One captured from-import row: importer module plus the resolver's four fields.
type DoorImportRecord = tuple[str, str, str, str, str]
_LIFECYCLE_DOOR_MODULE = _module_name(REPO_ROOT / LIFECYCLE_DOOR)
_CACHED_FACTS: DoorFacts | None = None


def is_door_file(relative: str) -> bool:
    return relative in DOOR_PATHS


@cache
def door_modules(paths: tuple[pathlib.Path, ...]) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """Parse every walked module once per path tuple; the census indexes this tuple."""
    return tuple((path, canonical_tree(path)) for path in paths)


def _origin_path(entry: object) -> pathlib.Path:
    """The path inside a full definition row or a streamed path-only row."""
    if isinstance(entry, pathlib.Path):
        return entry
    if isinstance(entry, tuple) and entry:
        first = entry[0]
        if isinstance(first, pathlib.Path):
            return first
    raise TypeError(f"door origin row carries no path: {entry!r}")


def is_door_origin(index: Mapping[str, Sequence[object]], name: str) -> bool:
    """Is ``name`` defined exactly once, in the door? Two definitions raise, never excuse."""
    origin = index.get(name, ())
    assert len(origin) <= 1, f"ambiguous definition {name}: {[str(_origin_path(row)) for row in origin]}"
    return bool(origin) and relative_posix(_origin_path(origin[0])) == LIFECYCLE_DOOR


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


def _door_defs_in(index: DoorIndexView, module: str) -> list[str]:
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


def _door_definitions(tree: ast.Module, path: pathlib.Path, module: str) -> list[tuple[str, pathlib.Path]]:
    """Qualified origin rows for door cancel/shutdown definitions in one module."""
    found: list[tuple[str, pathlib.Path]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in DOOR_CANCEL_DEFS:
            found.append((f"{module}.{node.name}", path))
        elif isinstance(node, ast.ClassDef):
            if node.name in DOOR_CANCEL_DEFS:
                found.append((f"{module}.{node.name}", path))
            for child in node.body:
                if (
                    isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and child.name in DOOR_CANCEL_DEFS
                ):
                    found.append((f"{module}.{node.name}.{child.name}", path))
    return found


def _door_imports(tree: ast.Module, path: pathlib.Path, module: str) -> tuple[DoorImportRecord, ...]:
    """From-import facts that can name the door, with the importer's module recorded."""
    return tuple(
        (module, absolute, prefix, imported, local)
        for absolute, prefix, imported, local in _module_from_imports(tree, path)
        if imported in DOOR_CANCEL_DEFS or f"{absolute}.{imported}" == _LIFECYCLE_DOOR_MODULE
    )


def _file_door_imports(tree: ast.Module, path: pathlib.Path) -> tuple[DoorImportRecord, ...]:
    """The door-relevant from-import facts for one file."""
    return _door_imports(tree, path, _module_name(path))


def _exports_from_records(records: Iterable[DoorImportRecord], index: DoorIndexView) -> dict[str, str]:
    """Map one-hop re-exports to the door from captured from-import facts."""
    exports: dict[str, str] = {}
    for module, absolute, _prefix, imported, local in records:
        if imported in DOOR_CANCEL_DEFS and is_door_origin(index, f"{absolute}.{imported}"):
            exports[f"{module}.{local}"] = LIFECYCLE_DOOR
    return exports


class _DoorFactsBuilder:
    """Accumulates streamed door definitions and imports without retaining trees."""

    def __init__(self) -> None:
        self._origins: dict[str, list[pathlib.Path]] = {}
        self._imports: list[DoorImportRecord] = []

    def add(self, tree: ast.Module, path: pathlib.Path) -> tuple[DoorImportRecord, ...]:
        """Record one module's door facts and return its own imports for later call checks."""
        module = _module_name(path)
        for name, origin in _door_definitions(tree, path, module):
            self._origins.setdefault(name, []).append(origin)
        records = _door_imports(tree, path, module)
        self._imports.extend(records)
        return records

    def facts(self) -> DoorFacts:
        """Freeze the accumulated facts into the tree-free session shape."""
        index = {name: tuple(rows) for name, rows in self._origins.items()}
        return index, _exports_from_records(self._imports, index)


def _streamed_door_facts(paths: Iterable[pathlib.Path]) -> DoorFacts:
    """Build door facts in one streaming pass; no AST or parse cache survives it."""
    from tests._walk_primitives import _streamed_trees

    builder = _DoorFactsBuilder()
    for path, tree in _streamed_trees(paths):
        builder.add(tree, path)
    return builder.facts()


def _cached_door_facts() -> DoorFacts | None:
    """The session's tree-free door facts, or None before the first stream."""
    return _CACHED_FACTS


def _remember_door_facts(facts: DoorFacts) -> None:
    """Cache tree-free door facts for later single-tree probes."""
    global _CACHED_FACTS
    _CACHED_FACTS = facts


def _clear_cached_door_facts() -> None:
    """Drop the session's tree-free door facts; the result-cache owner calls this on full reset."""
    global _CACHED_FACTS
    _CACHED_FACTS = None


def _door_facts_for(paths: tuple[pathlib.Path, ...]) -> DoorFacts:
    """The session's door facts, streaming every path on the first ask."""
    facts = _CACHED_FACTS
    if facts is None:
        facts = _streamed_door_facts(paths)
        _remember_door_facts(facts)
    return facts


def _spellings_from_records(records: Iterable[DoorImportRecord], index: DoorIndexView) -> set[str]:
    """The relative spellings captured imports give to a door cancel/shutdown."""
    spellings: set[str] = set()
    for _module, absolute, prefix, imported, local in records:
        if prefix == absolute:
            continue
        if imported in DOOR_CANCEL_DEFS and is_door_origin(index, f"{absolute}.{imported}"):
            spellings.add(f"{prefix}.{imported}")
        spellings.update(f"{local}.{name}" for name in _door_defs_in(index, f"{absolute}.{imported}"))
    return spellings


def _relative_spellings(tree: ast.Module, path: pathlib.Path, index: DoorIndexView) -> set[str]:
    """The call spellings this tree's relative imports give to a door cancel/shutdown.

    A symbol import spells ``module.def``; a submodule import (``from . import
    job_lifecycle``) spells ``local.def``, which no definition index key covers.
    """
    module = _module_name(path)
    records = (
        (module, absolute, prefix, imported, local)
        for absolute, prefix, imported, local in _module_from_imports(tree, path)
    )
    return _spellings_from_records(records, index)


def _door_called_with_facts(tree: ast.Module, call: ast.Call, path: pathlib.Path, facts: DoorFacts) -> bool:
    """Facts-based door resolution for one call, preserving the definition-module law."""
    name = resolved_call_name(tree, call)
    if name.rsplit(".", 1)[-1] not in DOOR_CANCEL_DEFS:
        return False
    index, exports = facts
    if exports.get(name) == LIFECYCLE_DOOR or is_door_origin(index, name):
        return True
    return name in _relative_spellings(tree, path, index)


def door_called(tree: ast.Module, call: ast.Call, path: pathlib.Path, modules: DoorModules) -> bool:
    """Is ``call`` a door cancel/shutdown reached by definition, not by its name?

    Resolution is the definition module, never the spelling: a foreign same-named def is quiet,
    a one-hop re-export still reds, and a relative import resolves through ``path``'s package.
    """
    index, exports = door_exports(modules)
    return _door_called_with_facts(tree, call, path, (index, exports))


def _door_rows_with_facts(tree: ast.Module, path: pathlib.Path, facts: DoorFacts) -> list[str]:
    """Door call sites in one tree, from precomputed facts, in node order."""
    relative = relative_posix(path)
    if is_door_file(relative) or relative in DOOR_TEST_FILES:
        return []
    return [
        offender_at(path, node, DOOR_CALL_MESSAGE)
        for node in nodes_of(tree)
        if isinstance(node, ast.Call) and _door_called_with_facts(tree, node, path, facts)
    ]


def door_rows(tree: ast.Module, path: pathlib.Path, modules: DoorModules) -> list[str]:
    """Every door cancel/shutdown call site in one module, in node order.

    The door's own module and its admitted conformance probes report none: they ARE the
    surface, so a row there would be the door counting itself.
    """
    index, exports = door_exports(modules)
    return _door_rows_with_facts(tree, path, (index, exports))


def _door_candidates(tree: ast.Module, path: pathlib.Path) -> list[tuple[int, str]]:
    """``(lineno, resolved name)`` for door-named calls in one non-exempt module."""
    relative = relative_posix(path)
    if is_door_file(relative) or relative in DOOR_TEST_FILES:
        return []
    found: list[tuple[int, str]] = []
    for node in nodes_of(tree):
        if not isinstance(node, ast.Call):
            continue
        name = resolved_call_name(tree, node)
        if name.rsplit(".", 1)[-1] in DOOR_CANCEL_DEFS:
            found.append((node.lineno, name))
    return found


def _door_rows_from_candidates(
    path: pathlib.Path,
    candidates: list[tuple[int, str]],
    records: tuple[DoorImportRecord, ...],
    facts: DoorFacts,
) -> list[str]:
    """Resolve recorded door-named calls against final facts, preserving spills and order."""
    index, exports = facts
    spellings: set[str] | None = None
    rows: list[str] = []
    for lineno, name in candidates:
        if exports.get(name) == LIFECYCLE_DOOR or is_door_origin(index, name):
            rows.append(offender(path, lineno, DOOR_CALL_MESSAGE))
            continue
        if spellings is None:
            spellings = _spellings_from_records(records, index)
        if name in spellings:
            rows.append(offender(path, lineno, DOOR_CALL_MESSAGE))
    return rows
