"""The helpers more than one themed invariant module needs.

``assert_trees_clean`` is the one tree-wide sweep every check depends on;
``_enclosing_*`` answer "what def encloses this node?"; function_defs opens scans.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable, Iterable, Mapping
from functools import cache, lru_cache
from pathlib import Path

from tests._walk_primitives import import_roots
from tests.chokepoint_paths import APP_ROOT, APP_ROOTS, REPO_ROOT, relative_posix
from tests.chokepoint_walks import app_trees, assignment_targets, canonical_tree, nodes_of, resolved_call_name
from tests.property_registry import Property

__all__ = [
    "DefinitionNode",
    "FunctionNode",
    "_module_definition_index",
    "_module_name",
    "all_value",
    "app_names",
    "assert_ratchet_within",
    "assert_trees_clean",
    "function_defs",
    "module_level_bindings",
    "top_level_bindings",
]


def app_names() -> set[str]:
    """Every name the app tree spells: every def/class/attr/alias a detector could target.

    Memoized on the files' mtime/size key, so an edited tree re-collects.
    """
    return _app_names(_app_tree_key())


def _app_tree_key() -> tuple[tuple[str, int, int], ...]:
    """The parse-cache key of every app module, one stat pass per call."""
    return tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in _app_file_paths())


def _app_file_paths() -> list[pathlib.Path]:
    """Every app-surface module (core + rest + mcp, Wave A) minus pycache."""
    return [path for root in APP_ROOTS for path in root.rglob("*.py") if "__pycache__" not in path.parts]


@cache
def _app_names(_key: tuple[tuple[str, int, int], ...]) -> set[str]:
    names: set[str] = set()
    for path in _app_file_paths():
        for node in ast.walk(canonical_tree(path)):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                names.add(node.name)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.id)
            elif isinstance(node, ast.Import | ast.ImportFrom):
                names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
    return names


type FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def function_defs(tree: ast.AST) -> list[FunctionNode]:
    """Every function definition in ``tree``, sync or async, in source order.

    The opening move of most shape detectors, written once; a parenthesised
    copy in each detector is how two end up walking different node sets.
    """
    return [node for node in nodes_of(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


def assert_trees_clean(
    detector: Callable[[ast.Module, Path], list[str]],
    message: str,
    *,
    trees: Iterable[tuple[Path, ast.Module]] | None = None,
) -> None:
    """Sweep every module through `detector` and fail on the offenders it finds.

    One tree-wide walk rather than ~60 copied walks; ``trees`` defaults to the
    whole app tree so a forgotten sweep fails loud instead of passing empty.
    """
    offenders = [
        hit for path, tree in (app_trees() if trees is None else trees) for hit in detector(tree, path)
    ]
    assert not offenders, f"{message}: {'; '.join(offenders)}"


def assert_ratchet_within(
    row: str,
    counts: Mapping[str, int],
    ratchet: Mapping[str, int],
    offenders: Callable[[str], list[str]],
    *,
    subject: str,
) -> None:
    """Fail when one ratchet row's measured count exceeds its pinned ceiling."""
    found = counts[row]
    pinned = ratchet[row]
    assert found <= pinned, f"{row}: {found} {subject} exceed {pinned}:\n" + "\n  ".join(offenders(row))


def top_level_bindings(tree: ast.Module, *, include_imports: bool = True) -> set[str]:
    """Every name a module binds at top level; imports included unless excluded."""
    bound: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.TypeAlias):
            bound.add(node.name.id)
        elif isinstance(node, ast.Assign):
            bound.update(target.id for target in assignment_targets(node) if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            bound.add(node.target.id)
        elif include_imports and isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound.add(alias.asname or alias.name.rsplit(".", 1)[-1])
    return bound


def all_value(tree: ast.Module) -> ast.expr | None:
    """The single ``__all__`` assignment's value, or None when the module has no one home for it."""
    values = [
        node.value
        for node in tree.body
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets)
        )
        or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "__all__"
        )
    ]
    return values[0] if len(values) == 1 else None


def module_level_bindings(module: ast.Module) -> set[str]:
    """Names bound at the top level of ``module``: defs, classes, assigns, ``__all__``."""
    return top_level_bindings(module, include_imports=False)


def _enclosing_nodes(tree: ast.AST, matches: Callable[[ast.AST], bool]) -> list[tuple[ast.AST, str]]:
    """``(node, innermost enclosing function name)`` for every node ``matches`` accepts.

    ``nodes_of`` has no parent links, so this descends per module to
    read ownership from the enclosing function name via a predicate.
    """
    found: list[tuple[ast.AST, str]] = []

    def visit(node: ast.AST, enclosing: str) -> None:
        for child in ast.iter_child_nodes(node):
            if matches(child):
                found.append((child, enclosing))
            name = (
                child.name
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                else enclosing
            )
            visit(child, name)

    visit(tree, "<module>")
    return found


def _enclosing_calls(tree: ast.AST, target: str) -> list[tuple[ast.Call, str]]:
    """``(call, innermost enclosing function name)`` for calls to ``target``.

    The narrowing ``if`` is what types the result as calls rather than nodes; the
    predicate in :func:`_enclosing_nodes` cannot, because it is a bare callable.
    """
    return [
        (node, enclosing)
        for node, enclosing in _enclosing_nodes(
            tree,
            lambda child: (
                isinstance(child, ast.Call) and resolved_call_name(tree, child).rsplit(".", 1)[-1] == target
            ),
        )
        if isinstance(node, ast.Call)
    ]


def all_entries(value: ast.expr | None) -> list[str] | None:
    """The names an ``__all__`` value spells out, in source order, or None when the value is
    not one literal of string constants -- a computed member is no declaration at all."""
    if not isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        return None
    names: list[str] = []
    for element in value.elts:
        if not (isinstance(element, ast.Constant) and isinstance(element.value, str)):
            return None
        names.append(element.value)
    return names


def _declared_public_symbols(tree: ast.Module) -> set[str] | None:
    value = all_value(tree)
    if value is None:
        return None
    entries = all_entries(value)
    return None if entries is None else set(entries)


# Same shape as the detectors above: an AST walk over app/, a synthetic *_bites companion proving the
# predicate fires, and no hand-maintained exemption list.


def _enclosing_defs(node: ast.AST, root: ast.AST) -> list[str]:
    """The enclosing ``def``/``class`` names from innermost outward.

    AST has no parent pointers, so a parent map is built per tree; the walk is
    O(nodes) and the detectors call it only on a handful of matched nodes.
    """
    parents: dict[int, ast.AST] = {}
    stack = [root]
    while stack:
        parent = stack.pop()
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
            stack.append(child)
    names: list[str] = []
    current: ast.AST | None = node
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(current.name)
        current = parents.get(id(current))
    return names


def _relative_app_path(path: pathlib.Path) -> str:
    try:
        return relative_posix(path)
    except ValueError:
        return path.as_posix()


def _synthetic_app_tree(source: str) -> ast.AST:
    """Parse a synthetic module as if it lived at the app-tree root.

    Proof sources are written inline as one string per shape, so a detector
    proof reads as the shape it forbids rather than as harness plumbing.
    """
    return ast.parse(source)


def assert_property_detector_bites(
    prop: Property,
    detector,
    *,
    caught: dict[str, tuple[str | dict[str, str], int]],
    quiet: str | dict[str, str | dict[str, str]],
    quiet_path: pathlib.Path | None = None,
) -> None:
    """Prove a property detector has teeth, in-process, without a break/restore cycle.

    ``caught`` maps a label to (source, exact offender count); a detector that
    cannot recognise its own property fails here, not in production.
    """
    path = APP_ROOT / "_synthetic.py"

    def run_case(source: str | dict[str, str], default_path: pathlib.Path) -> list[str]:
        if isinstance(source, str):
            return list(detector(_synthetic_app_tree(source), default_path, prop))
        modules = [
            (REPO_ROOT / relative, ast.parse(module_source)) for relative, module_source in source.items()
        ]
        primary_path, primary_tree = modules[-1]
        return list(detector(primary_tree, primary_path, prop, modules=modules))

    for label, (source, expected) in caught.items():
        offenders = run_case(source, path)
        assert len(offenders) == expected, (
            f"{prop.name} detector: {label} shape produced {len(offenders)} offenders, "
            f"expected {expected}: {offenders}"
        )
    resolved_quiet_path = quiet_path or path
    quiet_sources = quiet if isinstance(quiet, dict) else {"owner delegation": quiet}
    for label, source in quiet_sources.items():
        quiet_offenders = run_case(source, resolved_quiet_path)
        assert not quiet_offenders, f"{prop.name} detector flagged {label}: {quiet_offenders}"


def _module_name(path: pathlib.Path) -> str:
    """A module's import name from its repo path, past any member-package prefix."""
    relative = _relative_app_path(path)
    if relative.endswith("/__init__.py"):
        relative = relative[: -len("/__init__.py")]
    elif relative.endswith(".py"):
        relative = relative[:-3]
    parts = relative.split("/")
    tokens = {root.rsplit("/", 1)[-1] for root in import_roots()}
    for index, part in enumerate(parts):
        if part in tokens:
            parts = parts[index:]
            break
    return ".".join(parts)


#: A module-level symbol ``_module_definition_index`` records. Naming the three keeps the guarantee where it
#: is established.
type DefinitionNode = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


# A caller's module set: the cached app-tuple, a synthetic list, or none.
type ModuleSet = tuple[tuple[pathlib.Path, ast.Module], ...] | list[tuple[pathlib.Path, ast.Module]] | None


def _private_from_import_names(
    tree: ast.Module,
    targets: Callable[[str], bool],
    here: str,
) -> dict[str, int]:
    """``module.name -> lineno`` for private names from-imported across a boundary.

    Both private-import gates (app/-internal and the suite's support surface) walk the same shape: every
    ``from X import _y`` whose module passes ``targets`` and is not the importing module's own name.
    """
    found: dict[str, int] = {}
    from tests.chokepoint_walks import from_imports

    for node in from_imports(tree):
        if not node.module or node.level or not targets(node.module):
            continue
        owner, _, _leaf = node.module.rpartition(".")
        if owner == here or node.module == here:
            continue
        for alias in node.names:
            if alias.name.startswith("_") and not alias.name.startswith("__"):
                found.setdefault(f"{node.module}.{alias.name}", node.lineno)
    return found


def _module_definition_index(
    modules: ModuleSet,
) -> dict[str, list[tuple[pathlib.Path, ast.Module, DefinitionNode]]]:
    """Module-qualified definition index over `modules`, built once per tuple.

    Callers pass the same cached trees tuple session-wide, so one build serves
    every registry site; ``None`` or a list (synthetic proofs) is uncached.
    """
    if isinstance(modules, list) or modules is None:
        return _index_modules(modules)
    return _module_definition_index_cached(modules)


@lru_cache(maxsize=8)
def _module_definition_index_cached(
    modules: tuple[tuple[pathlib.Path, ast.Module], ...],
) -> dict[str, list[tuple[pathlib.Path, ast.Module, DefinitionNode]]]:
    """The cached tuple branch of :func:`_module_definition_index`."""
    return _index_modules(modules)


def _index_modules(
    modules: ModuleSet,
) -> dict[str, list[tuple[pathlib.Path, ast.Module, DefinitionNode]]]:
    index: dict[str, list[tuple[pathlib.Path, ast.Module, DefinitionNode]]] = {}
    for path, tree in modules or ():
        module = _module_name(path)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                index.setdefault(f"{module}.{node.name}", []).append((path, tree, node))
            elif isinstance(node, ast.ClassDef):
                index.setdefault(f"{module}.{node.name}", []).append((path, tree, node))
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        index.setdefault(f"{module}.{node.name}.{child.name}", []).append((path, tree, child))
    return index
