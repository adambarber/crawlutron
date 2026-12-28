"""The test tree's one door onto the walk primitives, whose bodies live in ``scripts``.

Every name below still resolves through this module, so the suite's importers keep
their single door while ``scripts/`` no longer imports the test tree (#2010).
"""

import ast
import io
import pathlib
import re
import sys
import tokenize
import weakref
from collections.abc import Callable, Iterable, Iterator, Sequence
from functools import cache
from typing import Protocol, cast

# Redundant aliases are explicit re-exports: the suite imports these names from here.
from scripts.walk_primitives import _PARSE_CACHE as _PARSE_CACHE
from scripts.walk_primitives import _TREES_BY_PATH as _TREES_BY_PATH
from scripts.walk_primitives import _parsed_copy as _parsed_copy
from scripts.walk_primitives import (
    canonical_tree,
    canonical_tree_from_source,
    discovered_files,
    read_file_text,
)
from scripts.walk_primitives import clear_discovery_cache as clear_discovery_cache
from scripts.walk_primitives import parsed_source as parsed_source
from scripts.walk_primitives import tree_paths_under as tree_paths_under
from scripts.walk_primitives import trees_under as trees_under
from utils.paths import (
    ADMISSION_ROOT,
    APP_ROOT,
    APP_ROOTS,
    MCP_ROOT,
    PACKAGE_ROOTS,
    REPO_ROOT,
    REST_ROOT,
    SAFE_URL_ROOT,
    SCAN_ROOTS,
    TESTS_DIR,
    TRANSPORT_DIR,
    get_test_roots,
    import_roots,
    is_exempt,
    member_import_names,
    member_src_roots,
    package_roots,
    path_components,
    prepend_member_roots,
    python_bearing_roots,
    relative_posix,
    root_module_files,
    scan_roots,
    uv_workspace_members,
    workspace_package_dirs,
    workspace_project,
)

__all__ = [
    "ADMISSION_ROOT",
    "APP_ROOT",
    "APP_ROOTS",
    "COMMAND_TOKENS",
    "MCP_ROOT",
    "PACKAGE_ROOTS",
    "REPO_ROOT",
    "REST_ROOT",
    "SAFE_URL_ROOT",
    "SCAN_ROOTS",
    "TESTS_DIR",
    "TRANSPORT_DIR",
    "canonical_tree",
    "canonical_tree_from_source",
    "discovered_files",
    "get_test_roots",
    "import_roots",
    "is_exempt",
    "member_import_names",
    "member_src_roots",
    "package_roots",
    "path_components",
    "prepend_member_roots",
    "python_bearing_roots",
    "python_files_under",
    "reachable_command_texts",
    "read_file_text",
    "relative_posix",
    "root_module_files",
    "scan_findings",
    "scan_roots",
    "scanned_files",
    "tree_paths_under",
    "uv_workspace_members",
    "workspace_package_dirs",
    "workspace_project",
]


COMMAND_TOKENS = re.compile(r"[^\s\"';|&()<>]+")


def reachable_command_texts(run: str, root: pathlib.Path) -> list[str]:
    """An action's line plus every repo shell script it names, read through the door.

    A wrapper such as scripts/refresh_branch.sh runs git and pre-commit for the
    caller, so reading only the action's line would miss the chain it starts.
    """
    texts = [run]
    seen: set[pathlib.Path] = set()
    index = 0
    while index < len(texts):
        for token in COMMAND_TOKENS.findall(texts[index]):
            script = root / token
            if (token.endswith(".sh") or token.startswith("scripts/")) and script.is_file():
                if script not in seen:
                    seen.add(script)
                    texts.append(read_file_text(script, errors="replace"))
        index += 1
    return texts


def string_constants(tree: ast.AST) -> list[tuple[int, str]]:
    """Every string Constant with its line, including f-string literal fragments."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append((node.lineno, node.value))
        elif isinstance(node, ast.JoinedStr):
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    found.append((value.lineno, value.value))
    return found


def comment_lines(source: str) -> list[tuple[int, str]]:
    """Every comment token as ``(line, text)`` (tokenize: a # in a string is not one)."""
    return [
        (token.start[0], token.string)
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    ]


# The node sequence of every root any detector has walked, keyed by the root's identity.
_NODES_BY_ROOT: weakref.WeakKeyDictionary[ast.AST, tuple[ast.AST, ...]] = weakref.WeakKeyDictionary()


# The same sequence, narrowed to one node kind, keyed by kind then root.
_NODES_BY_KIND: weakref.WeakKeyDictionary[ast.AST, dict[str, tuple[ast.AST, ...]]] = (
    weakref.WeakKeyDictionary()
)


def nodes_of(root: ast.AST) -> tuple[ast.AST, ...]:
    """``tuple(ast.walk(root))``, materialized once per root and shared.

    Without it 40 detectors re-walked every AST; sub-walks served by the same
    cache share most of all. Byte-for-byte what ``ast.walk`` yields."""
    cached = _NODES_BY_ROOT.get(root)
    if cached is None:
        cached = tuple(ast.walk(root))
        _NODES_BY_ROOT[root] = cached
    return cached


# ``id(node) -> parent`` for every node of one root, keyed by the root's identity on the same weak terms as
# _NODES_BY_ROOT.
_PARENTS_BY_ROOT: weakref.WeakKeyDictionary[ast.AST, dict[int, ast.AST]] = weakref.WeakKeyDictionary()


def enclosing_function(
    node: ast.AST, parents: dict[int, ast.AST]
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The function that encloses `node`, or ``None`` if it is at module scope.

    :func:`parent_map` one level up; every "which function is this call in"
    detector wants it, and it was a three-line loop per detector."""
    owner = parents.get(id(node))
    while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
        owner = parents.get(id(owner))
    return owner


def parent_map(root: ast.AST) -> dict[int, ast.AST]:
    """``id(node) -> parent`` for every node in `root`, built once per root.

    :func:`nodes_of` one level down, keyed by ``id`` because that IS the
    question (``ast.AST`` hashes by identity anyway)."""
    cached = _PARENTS_BY_ROOT.get(root)
    if cached is None:
        cached = {id(child): parent for parent in nodes_of(root) for child in ast.iter_child_nodes(parent)}
        _PARENTS_BY_ROOT[root] = cached
    return cached


def lineno(node: ast.AST) -> int:
    """The source line of `node`.

    ``lineno`` lives on the ``expr``/``stmt`` subclasses, not on ``ast.AST``,
    so the one place that parses trees gets to claim it."""
    line = getattr(node, "lineno", None)
    if not isinstance(line, int):
        raise TypeError(f"{type(node).__name__} carries no lineno")
    return line


def _narrow(root: ast.AST, kind: str, *types: type[ast.AST]) -> tuple[ast.AST, ...]:
    """`nodes_of` filtered to `types`, cached under `kind`.

    Returns the base type because one cache cannot carry an element type per
    key; each walker re-asserts the isinstance to earn its precise return."""
    by_kind = _NODES_BY_KIND.get(root)
    if by_kind is None:
        by_kind = {}
        _NODES_BY_KIND[root] = by_kind
    found = by_kind.get(kind)
    if found is None:
        found = tuple(node for node in nodes_of(root) if isinstance(node, types))
        by_kind[kind] = found
    return found


def _walk_root_files(base: pathlib.Path, root: str) -> tuple[pathlib.Path, ...]:
    """Every .py under ``base / root`` (no ``__pycache__``); a root-level module is itself.

    The one per-root walk both declared_root_files and empty_scan_roots share; a gate
    walking nothing must fail loud, never green."""
    target = base / root
    if target.is_file():
        return (target,)
    if not target.is_dir():
        raise AssertionError(f"declared scan root does not exist: {root}/ (base {base})")
    return tuple(sorted(p for p in target.rglob("*.py") if "__pycache__" not in p.parts))


def python_files_under(root: str) -> tuple[pathlib.Path, ...]:
    """Every .py under one declared root: a directory walks, a root-level module is itself."""
    return _walk_root_files(REPO_ROOT, root)


@cache
def declared_root_files(root: str) -> tuple[pathlib.Path, ...]:
    """Every .py file under a declared repo-relative scan root; missing/empty FAILS LOUD. A gate iterating a
    nonexistent root is silently vacuous -- the app/ rename made the comment gate blind for months -- so a
    root resolving to nothing is a gate defect, never a green.
    """
    files = _walk_root_files(REPO_ROOT, root)
    if not files:
        raise AssertionError(f"declared scan root contains no .py files: {root}/ (gate would scan nothing)")
    return files


@cache
def scanned_files() -> tuple[pathlib.Path, ...]:
    """Every .py under the declared scan roots, via the cached vacuity-checked door."""
    return tuple(sorted(path for root in SCAN_ROOTS for path in declared_root_files(root)))


def scan_findings(detect: Callable[[pathlib.Path], Sequence[tuple[int, str]]]) -> list[str]:
    """`file:line detail` for every finding across all scanned files, one loop."""
    return [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{line} {detail}"
        for path in scanned_files()
        for line, detail in detect(path)
    ]


def empty_scan_roots(roots: tuple[str, ...], base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Declared roots resolving to zero .py files under ``base``: the vacuity failure, named.

    A dead root would green whatever gate walks it, so it is the walk-vacuity gate's
    finding; a missing root dir raises instead of returning empty, itself a gate defect."""
    empty: list[str] = []
    for root in roots:
        if not _walk_root_files(base, root):
            empty.append(root)
    return tuple(empty)


def file_tree(relative: str) -> tuple[pathlib.Path, ast.Module]:
    """Parse one module by its repo-relative path (e.g. crawlutron/service/webhooks.py)."""
    path = REPO_ROOT / relative
    return path, canonical_tree(path)


def offender(path: pathlib.Path, lineno: int, detail: str = "") -> str:
    """Format an offender as ``crawlutron/pkg/mod.py:lineno detail`` for messages."""
    label = f"{path.relative_to(REPO_ROOT)}:{lineno}"
    return f"{label} {detail}".strip()


def offender_at(path: pathlib.Path, node: ast.AST, *detail: str) -> str:
    """``offender`` reading the line number off the node, from message parts.

    The three-argument spelling wraps exactly when the message is longest, so
    twelve wrapped detectors read as clones; joining here keeps them one line."""
    return offender(path, lineno(node), "".join(detail))


def attribute_call_on(call: ast.Call, obj: str, attr: str) -> bool:
    """True if ``call`` is ``<obj>.<attr>(...)``."""
    return (
        isinstance(call.func, ast.Attribute)
        and call.func.attr == attr
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == obj
    )


class _CacheInfo(Protocol):
    currsize: int


class _Cached(Protocol):
    def cache_clear(self) -> None: ...

    def cache_info(self) -> _CacheInfo: ...


#: The explicit walk/AST cache registry: caches cleared per test because they retain
#: ASTs or are keyed by them. Result caches register their own process-state owners.
_WALK_CACHE_ATTRS: tuple[tuple[str, str], ...] = (
    ("tests._walk_readers", "local_subtree"),
    ("tests._walk_readers", "local_calls"),
    ("tests._walk_resolution", "_import_bindings"),
    ("tests._walk_trees", "_app_trees"),
    ("tests.invariants._shared", "_module_definition_index_cached"),
    ("tests.invariants._registry_machinery", "_tree_definitions"),
    ("tests.invariants._lifecycle_door", "door_modules"),
    ("tests.invariants._lifecycle_door", "door_exports"),
    ("tests.invariants._timing_surface", "test_trees"),
    ("tests.invariants._clock_family", "suite_trees"),
    ("tests.invariants.test_env_documentation", "_app_and_scripts_sources"),
    ("tests.invariants.test_loop_blocking", "_atwin_twins"),
    ("tests.invariants.test_loop_blocking", "_offloaded_nodes"),
    ("tests.invariants.test_loop_blocking", "_blocking_sites"),
    ("tests.invariants.test_loop_blocking", "_blocking_sites_of_tree"),
    ("tests.invariants.test_no_timing_assertions", "_clock_parts"),
    ("tests.invariants.test_registry_robots", "_source_and_literals"),
    ("tests.test_metrics_budget", "_candidates"),
    # path-derived, but per-test like the base reset: tmp_path call sites keep keys distinct.
    ("utils.paths", "python_bearing_roots"),
)


def _loaded_registered(attrs: tuple[tuple[str, str], ...]) -> tuple[_Cached, ...]:
    """Every loaded cache named by ``attrs``, in declared order."""
    caches: list[_Cached] = []
    for module_name, attribute in attrs:
        module = sys.modules.get(module_name)
        if module is None:
            continue
        caches.append(cast(_Cached, getattr(module, attribute)))
    return tuple(caches)


def _loaded_caches() -> tuple[_Cached, ...]:
    """Every loaded explicit walk/AST cache from the registry, in declared order."""
    return _loaded_registered(_WALK_CACHE_ATTRS)


#: Explicit test-suite result and path-cache registry, cleared only on full reset:
#: values are tree-derived or path-derived results, never retained ASTs.
_RESULT_CACHE_ATTRS: tuple[tuple[str, str], ...] = (
    ("tests._walk_resolution", "module_name"),
    ("tests._walk_trees", "_app_files"),
    ("tests.invariants._timing_surface", "surface_paths"),
    ("tests.invariants._shared", "_app_names"),
    ("tests.invariants._doc_symbols", "_app_symbol_definitions"),
    ("tests.trees", "test_tree_module_names"),
    ("tests.invariants.test_interfaces", "_app_announced_names"),
    ("tests.invariants.test_tree_vocabulary", "_reference_index"),
    ("tests.invariants.test_readme_command_contract", "_cached_run"),
    ("tests.invariants.test_settings_field_readers", "_field_walker_frames"),
    ("tests.invariants.test_browser_cookies_read_through_accessors", "_owner_relative"),
    ("tests.invariants.test_browser_cookies_read_through_accessors", "_owner_path"),
)
_RESULT_CACHE_OWNER = f"{__name__}.results"


def _loaded_result_caches() -> tuple[_Cached, ...]:
    """Every loaded explicit result/path cache from the registry, in declared order."""
    return _loaded_registered(_RESULT_CACHE_ATTRS)


def reset_suite_result_caches() -> None:
    """Empty every loaded test-suite result or path cache and discovery on full reset."""
    from scripts import walk_primitives as door

    door.clear_discovery_cache()
    for cached in _loaded_result_caches():
        cached.cache_clear()


def _has_suite_result_cache_state() -> bool:
    """True while a registered result/path cache or the discovery memo is populated."""
    from scripts import walk_primitives as door

    if door._DISCOVERY_CACHE or door._DISCOVERY_CACHE_BYTES:
        return True
    return any(cached.cache_info().currsize for cached in _loaded_result_caches())


def _streamed_trees(paths: Iterable[pathlib.Path]) -> Iterator[tuple[pathlib.Path, ast.Module]]:
    """Parse each path uncached; evict node, parent and derived caches when the file is done."""
    from tests._walk_readers import local_calls, local_subtree
    from tests._walk_resolution import _import_bindings
    from tests.invariants._registry_machinery import _tree_definitions

    for path in paths:
        tree = parsed_source(read_file_text(path), filename=str(path))
        try:
            yield path, tree
        finally:
            for node in ast.walk(tree):
                _NODES_BY_ROOT.pop(node, None)
                _PARENTS_BY_ROOT.pop(node, None)
                _NODES_BY_KIND.pop(node, None)
            local_subtree.cache_clear()
            local_calls.cache_clear()
            _import_bindings.cache_clear()
            _tree_definitions.cache_clear()


def reset_walk_caches() -> None:
    """Empty the parse/tree caches and the explicit walk/AST cache registry."""
    from scripts import walk_primitives as door

    door.clear_tree_cache()
    _NODES_BY_ROOT.clear()
    _PARENTS_BY_ROOT.clear()
    _NODES_BY_KIND.clear()
    for cached in _loaded_caches():
        cached.cache_clear()


_COMMITTED_PREFIX = str(REPO_ROOT) + "/"


def _is_committed(entry_path: str) -> bool:
    """Whether a cached path belongs to this checkout's read-only committed tree."""
    return entry_path == str(REPO_ROOT) or entry_path.startswith(_COMMITTED_PREFIX)


def prune_walk_caches_per_test() -> None:
    """Drop temp-path parses and derived caches, keeping committed parse entries warm."""
    for key in [key for key in _PARSE_CACHE if not _is_committed(key[0])]:
        _PARSE_CACHE.pop(key, None)
    for path in [path for path in _TREES_BY_PATH if not _is_committed(str(path))]:
        _TREES_BY_PATH.pop(path, None)
    _NODES_BY_ROOT.clear()
    _PARENTS_BY_ROOT.clear()
    _NODES_BY_KIND.clear()
    for cached in _loaded_caches():
        cached.cache_clear()


def _has_prunable_walk_state() -> bool:
    """Whether any temp-owned parse or derived cache state would survive pruning."""
    if any(not _is_committed(str(path)) for path in _TREES_BY_PATH):
        return True
    if _NODES_BY_ROOT or _PARENTS_BY_ROOT or _NODES_BY_KIND:
        return True
    if any(cached.cache_info().currsize for cached in _loaded_caches()):
        return True
    return any(not _is_committed(key[0]) for key in _PARSE_CACHE)


def _has_walk_cache_state() -> bool:
    """Whether the walk/AST caches hold anything right now."""
    if _PARSE_CACHE or _TREES_BY_PATH or _NODES_BY_ROOT or _PARENTS_BY_ROOT or _NODES_BY_KIND:
        return True
    return any(cached.cache_info().currsize for cached in _loaded_caches())


from crawlutron.runtime import process_state as _process_state

_process_state.register(__name__, reset_walk_caches, _has_walk_cache_state, per_test=False)
_process_state.register(
    f"{__name__}.per_test", prune_walk_caches_per_test, _has_prunable_walk_state, per_test=True
)
_process_state.register(
    _RESULT_CACHE_OWNER, reset_suite_result_caches, _has_suite_result_cache_state, per_test=False
)
